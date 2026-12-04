// native side of module `disk`: a whole disk (a memory card in a reader) read and written sector by sector.
// Arguments are borrowed; results are owned by the caller. Resources are Int handles (1..DV_DISK_MAX).
// Every transfer bypasses the operating system's cache (O_DIRECT / FILE_FLAG_NO_BUFFERING), so a read
// after a write really comes from the card. Offsets and lengths are multiples of 512, at most 4 MiB.
#ifdef _WIN32
#include <winioctl.h>
#else
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include <dirent.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#if defined(__has_include) && __has_include(<linux/fs.h>)
#include <linux/fs.h>
#else   /* musl (--target linux) ships no kernel headers: the three requests, as <linux/fs.h> defines them */
#define BLKRRPART _IO(0x12, 95)
#define BLKSSZGET _IO(0x12, 104)
#define BLKGETSIZE64 _IOR(0x12, 114, size_t)
#endif
#ifndef O_DIRECT
#define O_DIRECT 040000          // x86/x86-64 Linux; <fcntl.h> hides it without _GNU_SOURCE
#endif
#endif

#define DV_DISK_MAX 8
#define DV_DISK_BUF (4 * 1024 * 1024)
#define DV_DISK_TIMEOUT_MS 30000
typedef struct {
    bool used, rw;
    int64_t size, sector;
    int stuck;                 // transfers in a row the disk did not finish in time (Windows)
#ifdef _WIN32
    HANDLE h, ev; HANDLE vols[32]; int nvols; wchar_t path[64];
#else
    int fd;
#endif
} dv_disk_t;
static dv_disk_t dv_disks[DV_DISK_MAX + 1];
static char dv_disk_errbuf[600];
static unsigned char* dv_disk_buf = NULL;     // one aligned transfer buffer for the whole program

static void dv_disk_err(const char* what, long code) {
    snprintf(dv_disk_errbuf, sizeof dv_disk_errbuf, "%s (code %ld)", what, code);
}
static unsigned char* dv_disk_buffer(void) {
    if (!dv_disk_buf) {
#ifdef _WIN32
        dv_disk_buf = VirtualAlloc(NULL, DV_DISK_BUF, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
#else
        void* p = NULL; if (posix_memalign(&p, 4096, DV_DISK_BUF) != 0) p = NULL; dv_disk_buf = p;
#endif
        if (!dv_disk_buf) dv_trap("out of memory for the disk buffer", "disk");
    }
    return dv_disk_buf;
}
static dv_disk_t* dv_disk_get(int64_t h) {
    if (h < 1 || h > DV_DISK_MAX || !dv_disks[h].used) dv_trap("not an open disk handle", "disk");
    return &dv_disks[h];
}

// ---- the stamp: every 512-byte sector says who wrote it -------------------------------------------
// bytes 0..7 "DVSDCHK1", 8..15 seed, 16..23 the sector number it was written to, 24..511 a pseudo-random
// stream made from (seed, sector). A sector read back therefore tells: mine / written to ANOTHER address
// (the card maps two addresses to one place) / an older run / damaged / something else (zeros, junk).
static uint64_t dv_disk_mix(uint64_t x) {
    x ^= x >> 33; x *= 0xff51afd7ed558ccdULL; x ^= x >> 33; x *= 0xc4ceb9fe1a85ec53ULL; x ^= x >> 33; return x;
}
static void dv_disk_body(unsigned char* s, uint64_t seed, uint64_t lba) {
    uint64_t st = dv_disk_mix(seed ^ (lba * 0x9E3779B97F4A7C15ULL)) | 1;
    for (int i = 24; i < 512; i += 8) { st ^= st << 13; st ^= st >> 7; st ^= st << 17; memcpy(s + i, &st, 8); }
}
static void dv_disk_stamp(unsigned char* s, uint64_t seed, uint64_t lba) {
    memcpy(s, "DVSDCHK1", 8); memcpy(s + 8, &seed, 8); memcpy(s + 16, &lba, 8); dv_disk_body(s, seed, lba);
}

// ---- raw transfers ----------------------------------------------------------------------------------
static bool dv_disk_io(dv_disk_t* d, bool wr, int64_t at, unsigned char* buf, int64_t n) {
    if (at < 0 || n <= 0 || n > DV_DISK_BUF || at % 512 || n % 512) dv_trap("disk transfer: offset and length must be multiples of 512, length 512..4 MiB", "disk");
    if (wr && !d->rw) dv_trap("disk opened for reading only", "disk");
    if (at + n > d->size) { dv_disk_err("beyond the end of the disk", 0); return false; }
#ifdef _WIN32
    // overlapped transfer with a time limit: a fake card or a cheap reader may never answer a request;
    // then the request is cancelled and reported, instead of freezing the whole program
    OVERLAPPED ov; memset(&ov, 0, sizeof ov);
    ov.Offset = (DWORD)(at & 0xffffffff); ov.OffsetHigh = (DWORD)((uint64_t)at >> 32); ov.hEvent = d->ev;
    ResetEvent(d->ev);
    DWORD got = 0;
    BOOL ok = wr ? WriteFile(d->h, buf, (DWORD)n, NULL, &ov) : ReadFile(d->h, buf, (DWORD)n, NULL, &ov);
    if (!ok && GetLastError() != ERROR_IO_PENDING) { d->stuck = 0; dv_disk_err(wr ? "write failed" : "read failed", (long)GetLastError()); return false; }
    if (WaitForSingleObject(d->ev, DV_DISK_TIMEOUT_MS) == WAIT_TIMEOUT) {
        CancelIoEx(d->h, &ov);
        GetOverlappedResult(d->h, &ov, &got, TRUE);       // wait until the cancelled request lets go of the buffer
        d->stuck++;
        dv_disk_err(wr ? "the card did not finish a write in 30 s" : "the card did not answer a read in 30 s", (long)d->stuck);
        return false;
    }
    if (!GetOverlappedResult(d->h, &ov, &got, FALSE)) { d->stuck = 0; dv_disk_err(wr ? "write failed" : "read failed", (long)GetLastError()); return false; }
    d->stuck = 0;
    if ((int64_t)got != n) { dv_disk_err(wr ? "short write" : "short read", (long)got); return false; }
#else
    int64_t done = 0;
    while (done < n) {
        ssize_t k = wr ? pwrite(d->fd, buf + done, (size_t)(n - done), (off_t)(at + done))
                       : pread(d->fd, buf + done, (size_t)(n - done), (off_t)(at + done));
        if (k < 0) { if (errno == EINTR) continue; dv_disk_err(wr ? "write failed" : "read failed", (long)errno); return false; }
        if (k == 0) { dv_disk_err(wr ? "short write" : "short read", (long)done); return false; }
        done += k;
    }
#endif
    return true;
}

static bool dv_disk_fill(int64_t h, int64_t at, int64_t n, int64_t seed) {
    dv_disk_t* d = dv_disk_get(h); unsigned char* b = dv_disk_buffer();
    for (int64_t i = 0; i < n / 512 && i < DV_DISK_BUF / 512; i++) dv_disk_stamp(b + i * 512, (uint64_t)seed, (uint64_t)(at / 512 + i));
    return dv_disk_io(d, true, at, b, n);
}
static bool dv_disk_zero(int64_t h, int64_t at, int64_t n) {
    dv_disk_t* d = dv_disk_get(h); unsigned char* b = dv_disk_buffer();
    if (n > 0 && n <= DV_DISK_BUF) memset(b, 0, (size_t)n);
    return dv_disk_io(d, true, at, b, n);
}
static bool dv_disk_write(int64_t h, int64_t at, dv_text data) {
    dv_disk_t* d = dv_disk_get(h); unsigned char* b = dv_disk_buffer();
    if (data.n > 0 && data.n <= DV_DISK_BUF) memcpy(b, data.p, (size_t)data.n);
    return dv_disk_io(d, true, at, b, data.n);
}
static O_Text dv_disk_read(int64_t h, int64_t at, int64_t n) {
    O_Text r = {0}; dv_disk_t* d = dv_disk_get(h); unsigned char* b = dv_disk_buffer();
    if (dv_disk_io(d, false, at, b, n)) { r.has = true; r.v = dv_text_new((const char*)b, n); }
    return r;
}
// reads n bytes at `at` and sorts every sector by its stamp:
// "own=.. lower=.. higher=.. hsrc=.. stale=.. bad=.. other=.. err=0|1"
//  own    = written here by this run          lower  = holds what this run wrote to a LOWER address
//  higher = holds what was written HIGHER     hsrc   = the lowest such higher address (sector number), -1
//  stale  = a stamp of another run            bad    = a stamp of this run with damaged contents
//  other  = no stamp at all (zeros, junk)     err=1  = the read itself failed (then all counts are 0)
//  first  = the first sector (counted from `at`) that is not `own`, -1 if every one is
static dv_text dv_disk_check_raw(int64_t h, int64_t at, int64_t n, int64_t seed) {
    dv_disk_t* d = dv_disk_get(h); unsigned char* b = dv_disk_buffer();
    char out[256];
    if (!dv_disk_io(d, false, at, b, n)) {
        int k = snprintf(out, sizeof out, "own=0 lower=0 higher=0 hsrc=-1 stale=0 bad=0 other=0 err=1 first=0");
        return dv_text_new(out, k);
    }
    long long own = 0, lower = 0, higher = 0, stale = 0, bad = 0, other = 0, hsrc = -1, first = -1;
    unsigned char want[512];
    for (int64_t i = 0; i < n / 512; i++) {
        unsigned char* s = b + i * 512; uint64_t lba = (uint64_t)(at / 512 + i), sd, sl;
        if (first < 0 && !(memcmp(s, "DVSDCHK1", 8) == 0 && memcmp(s + 8, &seed, 8) == 0 && memcmp(s + 16, &lba, 8) == 0)) first = i;
        if (memcmp(s, "DVSDCHK1", 8)) { other++; continue; }
        memcpy(&sd, s + 8, 8); memcpy(&sl, s + 16, 8);
        dv_disk_body(want, sd, sl);
        if (memcmp(s + 24, want + 24, 488)) { bad++; if (first < 0) first = i; continue; }
        if (sd != (uint64_t)seed) { stale++; continue; }
        if (sl == lba) own++;
        else if (sl < lba) lower++;
        else { higher++; if (hsrc < 0 || (long long)sl < hsrc) hsrc = (long long)sl; }
    }
    int k = snprintf(out, sizeof out, "own=%lld lower=%lld higher=%lld hsrc=%lld stale=%lld bad=%lld other=%lld err=0 first=%lld",
                     own, lower, higher, hsrc, stale, bad, other, first);
    return dv_text_new(out, k);
}

// the program's crash message (a trap) also goes to this file; "" = only to the console
static void dv_disk_trap_log(dv_text path) {
    int64_t n = path.n < (int64_t)sizeof dv_trap_log - 1 ? path.n : (int64_t)sizeof dv_trap_log - 1;
    memcpy(dv_trap_log, path.p, (size_t)n); dv_trap_log[n] = 0;
}
static int64_t dv_disk_size(int64_t h) { return dv_disk_get(h)->size; }
static int64_t dv_disk_stuck(int64_t h) { return dv_disk_get(h)->stuck; }
static int64_t dv_disk_sector(int64_t h) { return dv_disk_get(h)->sector; }
static dv_text dv_disk_error(void) { return dv_text_new(dv_disk_errbuf, (int64_t)strlen(dv_disk_errbuf)); }

// =====================================================================================================
#ifdef _WIN32
static dv_text dv_disk_platform(void) { return dv_text_new("windows", 7); }

static bool dv_disk_admin(void) {
    HANDLE tok = NULL; TOKEN_ELEVATION e; DWORD sz = 0; bool r = false;
    if (OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &tok)) {
        if (GetTokenInformation(tok, TokenElevation, &e, sizeof e, &sz)) r = e.TokenIsElevated != 0;
        CloseHandle(tok);
    }
    return r;
}
static bool dv_disk_elevate(void) {
    wchar_t exe[MAX_PATH]; if (!GetModuleFileNameW(NULL, exe, MAX_PATH)) return false;
    wchar_t dir[MAX_PATH]; wcscpy(dir, exe);                 // run in the exe's folder (runas would pick System32)
    wchar_t* cut = wcsrchr(dir, L'\\'); if (cut) *cut = 0;
    HINSTANCE r = ShellExecuteW(NULL, L"runas", exe, NULL, cut ? dir : NULL, SW_SHOWNORMAL);
    return (INT_PTR)r > 32;
}

// disk numbers a volume ("\\?\Volume{...}\" or "C:\") lies on; returns how many (0 if unknown)
static int dv_disk_vol_disks(const wchar_t* vol_with_slash, DWORD* nums, int max) {
    wchar_t p[MAX_PATH]; size_t L = wcslen(vol_with_slash);
    if (L + 5 >= MAX_PATH) return 0;
    if (vol_with_slash[0] == L'\\') { wcscpy(p, vol_with_slash); if (L && p[L - 1] == L'\\') p[L - 1] = 0; }
    else { swprintf(p, MAX_PATH, L"\\\\.\\%c:", vol_with_slash[0]); }
    HANDLE v = CreateFileW(p, 0, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_EXISTING, 0, NULL);
    if (v == INVALID_HANDLE_VALUE) return 0;
    unsigned char buf[sizeof(VOLUME_DISK_EXTENTS) + 16 * sizeof(DISK_EXTENT)]; DWORD got = 0; int k = 0;
    if (DeviceIoControl(v, IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS, NULL, 0, buf, sizeof buf, &got, NULL)) {
        VOLUME_DISK_EXTENTS* x = (VOLUME_DISK_EXTENTS*)buf;
        for (DWORD i = 0; i < x->NumberOfDiskExtents && k < max; i++) nums[k++] = x->Extents[i].DiskNumber;
    }
    CloseHandle(v);
    return k;
}

// "path \t size \t bus \t removable \t system \t letters \t name" per disk
static L_Text dv_disk_list_raw(void) {
    L_Text r = {0};
    wchar_t sysdir[MAX_PATH]; DWORD sysdisk[16]; int nsys = 0;
    if (GetSystemDirectoryW(sysdir, MAX_PATH)) { wchar_t root[4] = { sysdir[0], L':', L'\\', 0 }; nsys = dv_disk_vol_disks(root, sysdisk, 16); }
    char letters[64][32]; memset(letters, 0, sizeof letters);
    wchar_t vname[MAX_PATH]; HANDLE fv = FindFirstVolumeW(vname, MAX_PATH);
    if (fv != INVALID_HANDLE_VALUE) {
        do {
            DWORD nums[16]; int k = dv_disk_vol_disks(vname, nums, 16);
            wchar_t paths[512]; DWORD plen = 0;
            if (!k || !GetVolumePathNamesForVolumeNameW(vname, paths, 512, &plen)) continue;
            for (wchar_t* q = paths; *q; q += wcslen(q) + 1) {
                if (q[1] != L':') continue;
                for (int j = 0; j < k; j++) if (nums[j] < 64) {
                    size_t L = strlen(letters[nums[j]]);
                    if (L + 3 < sizeof letters[0]) { letters[nums[j]][L] = (char)q[0]; letters[nums[j]][L + 1] = ':'; letters[nums[j]][L + 2] = 0; }
                }
            }
        } while (FindNextVolumeW(fv, vname, MAX_PATH));
        FindVolumeClose(fv);
    }
    for (int i = 0; i < 64; i++) {
        wchar_t p[64]; swprintf(p, 64, L"\\\\.\\PhysicalDrive%d", i);
        HANDLE h = CreateFileW(p, 0, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_EXISTING, 0, NULL);
        if (h == INVALID_HANDLE_VALUE) continue;
        STORAGE_PROPERTY_QUERY q; memset(&q, 0, sizeof q); q.PropertyId = StorageDeviceProperty; q.QueryType = PropertyStandardQuery;
        unsigned char db[1024]; memset(db, 0, sizeof db); DWORD got = 0;
        const char* bus = "other"; int removable = 0; char name[200] = "";
        if (DeviceIoControl(h, IOCTL_STORAGE_QUERY_PROPERTY, &q, sizeof q, db, sizeof db, &got, NULL)) {
            STORAGE_DEVICE_DESCRIPTOR* dd = (STORAGE_DEVICE_DESCRIPTOR*)db;
            removable = dd->RemovableMedia ? 1 : 0;
            switch ((int)dd->BusType) { case 7: bus = "usb"; break; case 12: bus = "sd"; break; case 13: bus = "mmc"; break;
                case 11: bus = "sata"; break; case 17: bus = "nvme"; break; case 3: bus = "ata"; break; case 1: bus = "scsi"; break; default: bus = "other"; }
            const char* ven = dd->VendorIdOffset && dd->VendorIdOffset < got ? (const char*)db + dd->VendorIdOffset : "";
            const char* pro = dd->ProductIdOffset && dd->ProductIdOffset < got ? (const char*)db + dd->ProductIdOffset : "";
            snprintf(name, sizeof name, "%s %s", ven, pro);
            for (char* c = name; *c; c++) if (*c == '\t' || *c == '\n' || (unsigned char)*c < 32) *c = ' ';
        }
        DISK_GEOMETRY_EX g; long long size = 0;
        if (DeviceIoControl(h, IOCTL_DISK_GET_DRIVE_GEOMETRY_EX, NULL, 0, &g, sizeof g, &got, NULL)) size = (long long)g.DiskSize.QuadPart;
        CloseHandle(h);
        int sys = 0; for (int j = 0; j < nsys; j++) if ((int)sysdisk[j] == i) sys = 1;
        char line[400]; int k = snprintf(line, sizeof line, "\\\\.\\PhysicalDrive%d\t%lld\t%s\t%d\t%d\t%s\t%s", i, size, bus, removable, sys, letters[i], name);
        L_Text_push(&r, dv_text_new(line, k));
    }
    return r;
}

static void dv_disk_unlock(dv_disk_t* d) {
    for (int i = 0; i < d->nvols; i++) {
        DWORD got; DeviceIoControl(d->vols[i], FSCTL_UNLOCK_VOLUME, NULL, 0, NULL, 0, &got, NULL); CloseHandle(d->vols[i]);
    }
    d->nvols = 0;
}
// Windows refuses writes into a mounted volume: every volume of this disk is locked and dismounted while
// the handle is open; closing the handle gives them back (and Windows mounts what it then finds).
static bool dv_disk_lock_volumes(dv_disk_t* d, int disknum) {
    wchar_t vname[MAX_PATH]; HANDLE fv = FindFirstVolumeW(vname, MAX_PATH); bool ok = true;
    if (fv == INVALID_HANDLE_VALUE) return true;
    do {
        DWORD nums[16]; int k = dv_disk_vol_disks(vname, nums, 16), mine = 0;
        for (int j = 0; j < k; j++) if ((int)nums[j] == disknum) mine = 1;
        if (!mine) continue;
        size_t L = wcslen(vname); if (L && vname[L - 1] == L'\\') vname[L - 1] = 0;
        HANDLE v = CreateFileW(vname, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_EXISTING, 0, NULL);
        if (v == INVALID_HANDLE_VALUE) { dv_disk_err("cannot open a volume of the card", (long)GetLastError()); ok = false; break; }
        DWORD got;
        if (!DeviceIoControl(v, FSCTL_LOCK_VOLUME, NULL, 0, NULL, 0, &got, NULL)) {
            dv_disk_err("the card is in use by another program (close its windows and files)", (long)GetLastError());
            CloseHandle(v); ok = false; break;
        }
        DeviceIoControl(v, FSCTL_DISMOUNT_VOLUME, NULL, 0, NULL, 0, &got, NULL);
        if (d->nvols < 32) d->vols[d->nvols++] = v; else CloseHandle(v);
    } while (FindNextVolumeW(fv, vname, MAX_PATH));
    FindVolumeClose(fv);
    return ok;
}

static int64_t dv_disk_open(dv_text path, bool rw) {
    int slot = 0; for (int i = 1; i <= DV_DISK_MAX; i++) if (!dv_disks[i].used) { slot = i; break; }
    if (!slot) { dv_disk_err("too many open disks", 0); return 0; }
    const char* pre = "\\\\.\\PhysicalDrive";
    if (path.n <= (int64_t)strlen(pre) || memcmp(path.p, pre, strlen(pre))) { dv_disk_err("not a \\\\.\\PhysicalDriveN path", 0); return 0; }
    int disknum = atoi(path.p + strlen(pre));
    dv_disk_t* d = &dv_disks[slot]; memset(d, 0, sizeof *d);
    if (rw && !dv_disk_lock_volumes(d, disknum)) { dv_disk_unlock(d); return 0; }
    wchar_t* w = dv_wide(path.p, path.n);
    if (wcslen(w) < 64) wcscpy(d->path, w);
    HANDLE q = CreateFileW(w, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_EXISTING, 0, NULL);
    if (q == INVALID_HANDLE_VALUE) {
        DWORD e = GetLastError(); free(w); dv_disk_unlock(d);
        dv_disk_err(e == ERROR_ACCESS_DENIED ? "access denied (run as administrator)" : "cannot open the disk", (long)e); return 0;
    }
    GET_LENGTH_INFORMATION li; DISK_GEOMETRY_EX g; DWORD got = 0;
    if (DeviceIoControl(q, IOCTL_DISK_GET_LENGTH_INFO, NULL, 0, &li, sizeof li, &got, NULL)) d->size = (int64_t)li.Length.QuadPart;
    if (DeviceIoControl(q, IOCTL_DISK_GET_DRIVE_GEOMETRY_EX, NULL, 0, &g, sizeof g, &got, NULL)) {
        d->sector = (int64_t)g.Geometry.BytesPerSector; if (!d->size) d->size = (int64_t)g.DiskSize.QuadPart;
    }
    CloseHandle(q);
    if (d->size <= 0) { free(w); dv_disk_unlock(d); dv_disk_err("no card in the reader (size 0)", 0); return 0; }
    if (d->sector != 512) { free(w); dv_disk_unlock(d); dv_disk_err("sector size is not 512", (long)d->sector); return 0; }
    d->h = CreateFileW(w, GENERIC_READ | (rw ? GENERIC_WRITE : 0), FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_EXISTING,
                       FILE_FLAG_NO_BUFFERING | FILE_FLAG_OVERLAPPED, NULL);
    free(w);
    if (d->h == INVALID_HANDLE_VALUE) {
        DWORD e = GetLastError(); dv_disk_unlock(d);
        dv_disk_err(e == ERROR_ACCESS_DENIED ? "access denied (run as administrator)" : "cannot open the disk", (long)e); return 0;
    }
    d->ev = CreateEventW(NULL, TRUE, FALSE, NULL);
    d->rw = rw; d->used = true;
    return slot;
}
static bool dv_disk_flush(int64_t h) { dv_disk_t* d = dv_disk_get(h); return FlushFileBuffers(d->h) != 0; }
static bool dv_disk_reread(int64_t h) {     // on a plain (not overlapped) handle of its own
    dv_disk_t* d = dv_disk_get(h); DWORD got;
    HANDLE q = CreateFileW(d->path, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_EXISTING, 0, NULL);
    if (q == INVALID_HANDLE_VALUE) return false;
    bool ok = DeviceIoControl(q, IOCTL_DISK_UPDATE_PROPERTIES, NULL, 0, NULL, 0, &got, NULL) != 0;
    CloseHandle(q); return ok;
}
static void dv_disk_close(int64_t h) {
    dv_disk_t* d = dv_disk_get(h);
    if (d->rw) FlushFileBuffers(d->h);
    CloseHandle(d->h); CloseHandle(d->ev); dv_disk_unlock(d); d->used = false;
}

// =====================================================================================================
#else
static dv_text dv_disk_platform(void) { return dv_text_new("linux", 5); }
static bool dv_disk_admin(void) { return geteuid() == 0; }
static bool dv_disk_elevate(void) { return false; }

static bool dv_disk_slurp(const char* path, char* out, size_t cap) {
    FILE* f = fopen(path, "r"); if (!f) { out[0] = 0; return false; }
    size_t k = fread(out, 1, cap - 1, f); fclose(f); out[k] = 0;
    while (k && (out[k - 1] == '\n' || out[k - 1] == ' ')) out[--k] = 0;
    for (char* c = out; *c; c++) if (*c == '\t' || *c == '\n') *c = ' ';
    return true;
}
// mount points of /dev/NAME and its partitions, comma-separated; *sys = holds /, /boot, /home, /usr, /var or swap
static void dv_disk_mounts(const char* dev, char* out, size_t cap, int* sys) {
    out[0] = 0; *sys = 0; size_t dl = strlen(dev);
    FILE* f = fopen("/proc/mounts", "r"); char line[1024];
    if (f) {
        while (fgets(line, sizeof line, f)) {
            char src[512], mp[512];
            if (sscanf(line, "%511s %511s", src, mp) != 2) continue;
            if (strncmp(src, dev, dl)) continue;
            char nx = src[dl];
            if (!(nx == 0 || (nx >= '0' && nx <= '9') || nx == 'p')) continue;
            if (!strcmp(mp, "/") || !strncmp(mp, "/boot", 5) || !strcmp(mp, "/home") || !strcmp(mp, "/usr") || !strcmp(mp, "/var")) *sys = 1;
            if (strlen(out) + strlen(mp) + 2 < cap) { if (out[0]) strcat(out, ","); strcat(out, mp); }
        }
        fclose(f);
    }
    f = fopen("/proc/swaps", "r");
    if (f) { while (fgets(line, sizeof line, f)) if (!strncmp(line, dev, dl)) *sys = 1; fclose(f); }
}
static L_Text dv_disk_list_raw(void) {
    L_Text r = {0}; DIR* dir = opendir("/sys/block"); struct dirent* e;
    if (!dir) return r;
    const char* test = getenv("DOVOD_DISK_TEST");   // device-mapper names starting with this are listed as bus "test"
    while ((e = readdir(dir)) != NULL) {
        const char* n = e->d_name; char p[600], v[256], dev[300], bus[16] = "other", name[300] = "";
        if (n[0] == '.') continue;
        if (!strncmp(n, "dm-", 3)) {
            if (!test || !test[0]) continue;
            snprintf(p, sizeof p, "/sys/block/%s/dm/name", n); dv_disk_slurp(p, v, sizeof v);
            if (strncmp(v, test, strlen(test))) continue;
            snprintf(dev, sizeof dev, "/dev/mapper/%s", v); strcpy(bus, "test"); snprintf(name, sizeof name, "test %s", v);
        } else if (!strncmp(n, "sd", 2) || !strncmp(n, "mmcblk", 6) || !strncmp(n, "nvme", 4)) {
            snprintf(dev, sizeof dev, "/dev/%s", n);
            char real[1024]; snprintf(p, sizeof p, "/sys/block/%s", n);
            ssize_t k = readlink(p, real, sizeof real - 1); real[k > 0 ? k : 0] = 0;
            if (!strncmp(n, "mmcblk", 6)) strcpy(bus, "sd");
            else if (!strncmp(n, "nvme", 4)) strcpy(bus, "nvme");
            else if (strstr(real, "/usb")) strcpy(bus, "usb");
            else strcpy(bus, "sata");
            char ven[128], mod[128];
            snprintf(p, sizeof p, "/sys/block/%s/device/vendor", n); dv_disk_slurp(p, ven, sizeof ven);
            snprintf(p, sizeof p, "/sys/block/%s/device/model", n); dv_disk_slurp(p, mod, sizeof mod);
            snprintf(name, sizeof name, "%s %s", ven, mod);
        } else continue;
        snprintf(p, sizeof p, "/sys/block/%s/size", n); dv_disk_slurp(p, v, sizeof v);
        long long size = atoll(v) * 512;
        snprintf(p, sizeof p, "/sys/block/%s/removable", n); dv_disk_slurp(p, v, sizeof v);
        int removable = atoi(v);
        char mounts[300]; int sys = 0;
        if (!strcmp(bus, "test")) { char real[64]; snprintf(real, sizeof real, "/dev/%s", n); dv_disk_mounts(real, mounts, sizeof mounts, &sys); }
        else dv_disk_mounts(dev, mounts, sizeof mounts, &sys);
        char line[1400]; int k = snprintf(line, sizeof line, "%s\t%lld\t%s\t%d\t%d\t%s\t%s", dev, size, bus, removable, sys, mounts, name);
        L_Text_push(&r, dv_text_new(line, k));
    }
    closedir(dir);
    return r;
}
static int64_t dv_disk_open(dv_text path, bool rw) {
    int slot = 0; for (int i = 1; i <= DV_DISK_MAX; i++) if (!dv_disks[i].used) { slot = i; break; }
    if (!slot) { dv_disk_err("too many open disks", 0); return 0; }
    if (path.n == 0 || path.n > 500 || memchr(path.p, 0, (size_t)path.n)) { dv_disk_err("bad path", 0); return 0; }
    char c[512]; memcpy(c, path.p, (size_t)path.n); c[path.n] = 0;
    // O_EXCL on a block device: refused while anything (a mounted file system) holds it
    int fd = open(c, (rw ? O_RDWR : O_RDONLY) | O_DIRECT | O_EXCL | O_CLOEXEC);
    if (fd < 0) {
        long e = errno;
        dv_disk_err(e == EBUSY ? "the disk is busy (mounted?)" : e == EACCES ? "access denied (run with sudo)" : "cannot open the disk", e);
        return 0;
    }
    struct stat st; dv_disk_t* d = &dv_disks[slot]; memset(d, 0, sizeof *d);
    if (fstat(fd, &st) != 0 || !S_ISBLK(st.st_mode)) { close(fd); dv_disk_err("not a block device", 0); return 0; }
    uint64_t sz = 0; int ss = 0;
    if (ioctl(fd, BLKGETSIZE64, &sz) != 0 || ioctl(fd, BLKSSZGET, &ss) != 0) { long e = errno; close(fd); dv_disk_err("cannot ask the disk its size", e); return 0; }
    if (sz == 0) { close(fd); dv_disk_err("no card in the reader (size 0)", 0); return 0; }
    if (ss != 512) { close(fd); dv_disk_err("sector size is not 512", ss); return 0; }
    d->fd = fd; d->size = (int64_t)sz; d->sector = ss; d->rw = rw; d->used = true;
    return slot;
}
static bool dv_disk_flush(int64_t h) { return fdatasync(dv_disk_get(h)->fd) == 0; }
static bool dv_disk_reread(int64_t h) { dv_disk_t* d = dv_disk_get(h); fsync(d->fd); return ioctl(d->fd, BLKRRPART) == 0; }
static void dv_disk_close(int64_t h) { dv_disk_t* d = dv_disk_get(h); if (d->rw) fdatasync(d->fd); close(d->fd); d->used = false; }
#endif

/* Read-only Windows clock receipt. No registry writes, UI, account or input. */
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0600
#endif
#include <windows.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

#define TICKS_PER_MINUTE INT64_C(600000000)
#define EPOCH_TICKS INT64_C(116444736000000000)

typedef void (__cdecl *tzset_fn)(void);
typedef int (__cdecl *localtime_fn)(struct tm *, const int64_t *);

static int calendar_ticks(const SYSTEMTIME *value, int64_t *ticks)
{
    FILETIME ft;
    ULARGE_INTEGER u;
    if (!SystemTimeToFileTime(value, &ft)) return 0;
    u.LowPart=ft.dwLowDateTime;
    u.HighPart=ft.dwHighDateTime;
    if (u.QuadPart > INT64_MAX) return 0;
    *ticks=(int64_t)u.QuadPart;
    return 1;
}

static int crt_offset(localtime_fn fn, int64_t utc_ticks, long *minutes, int *dst)
{
    struct tm local;
    SYSTEMTIME wall={0};
    int64_t local_ticks;
    int64_t seconds=(utc_ticks-EPOCH_TICKS)/INT64_C(10000000);
    memset(&local,0,sizeof(local));
    if (fn(&local,&seconds)!=0 || local.tm_year<70 || local.tm_year>200 ||
        local.tm_mon<0 || local.tm_mon>11 || local.tm_isdst<0) return 0;
    wall.wYear=(WORD)(local.tm_year+1900);
    wall.wMonth=(WORD)(local.tm_mon+1);
    wall.wDay=(WORD)local.tm_mday;
    wall.wHour=(WORD)local.tm_hour;
    wall.wMinute=(WORD)local.tm_min;
    wall.wSecond=(WORD)local.tm_sec;
    if (!calendar_ticks(&wall,&local_ticks)) return 0;
    int64_t diff=local_ticks-(seconds*INT64_C(10000000)+EPOCH_TICKS);
    if (diff%TICKS_PER_MINUTE || diff < -24*TICKS_PER_MINUTE || diff > 24*TICKS_PER_MINUTE)
        return 0;
    *minutes=(long)(diff/TICKS_PER_MINUTE);
    *dst=local.tm_isdst;
    return 1;
}

struct crt_receipt { int valid; long now,winter,summer; int dst_now,dst_winter,dst_summer; };

static struct crt_receipt probe_crt(const wchar_t *dll, int64_t now, int64_t winter, int64_t summer)
{
    struct crt_receipt r={0};
    HMODULE h=LoadLibraryW(dll);
    if (!h) return r;
    /* Load only the fixed CRT exports. Copy function pointer representation
       to avoid a mismatched prototype cast in strict compiler builds. */
    FARPROC z=GetProcAddress(h,"_tzset"), f=GetProcAddress(h,"_localtime64_s");
    tzset_fn tzset=NULL;
    localtime_fn localtime64=NULL;
    if (z && f && sizeof(z)==sizeof(tzset) && sizeof(f)==sizeof(localtime64)) {
        memcpy(&tzset,&z,sizeof(tzset));
        memcpy(&localtime64,&f,sizeof(localtime64));
        tzset();
        r.valid=crt_offset(localtime64,now,&r.now,&r.dst_now) &&
            crt_offset(localtime64,winter,&r.winter,&r.dst_winter) &&
            crt_offset(localtime64,summer,&r.summer,&r.dst_summer);
    }
    FreeLibrary(h);
    return r;
}

static void print_crt(const char *label, struct crt_receipt r)
{
    if (r.valid)
        printf(" %s_now_min=%ld %s_winter_min=%ld %s_summer_min=%ld %s_dst=%d",
               label,r.now,label,r.winter,label,r.summer,label,
               !!(r.dst_now || r.dst_winter || r.dst_summer));
    else printf(" %s=unavailable",label);
}

static int is_kst(struct crt_receipt r)
{
    return r.valid && r.now==540 && r.winter==540 && r.summer==540 &&
        !r.dst_now && !r.dst_winter && !r.dst_summer;
}

int main(int argc, char **argv)
{
    const int expect_kst=argc==2 && !strcmp(argv[1],"--expect-kst");
    if (argc!=1 && !expect_kst) return 3;
    SYSTEMTIME before,local,after,winter={0},summer={0};
    TIME_ZONE_INFORMATION tzi={0};
    DYNAMIC_TIME_ZONE_INFORMATION dynamic={0};
    int64_t u1=0,wall=0,u2=0,w=0,s=0;
    GetSystemTime(&before);
    GetLocalTime(&local);
    GetSystemTime(&after);
    DWORD state=GetTimeZoneInformation(&tzi);
    DWORD dyn_state=GetDynamicTimeZoneInformation(&dynamic);
    winter.wYear=summer.wYear=before.wYear;
    winter.wMonth=1; summer.wMonth=7;
    winter.wDay=summer.wDay=15;
    winter.wHour=summer.wHour=12;
    if (!calendar_ticks(&before,&u1) || !calendar_ticks(&local,&wall) ||
        !calendar_ticks(&after,&u2) || !calendar_ticks(&winter,&w) ||
        !calendar_ticks(&summer,&s) || u2<u1 || u2-u1>INT64_C(20000000) ||
        state==TIME_ZONE_ID_INVALID || dyn_state==TIME_ZONE_ID_INVALID) {
        puts("KAKAO_WINE_CLOCK win32=unavailable");
        return 2;
    }
    int64_t diff=wall-u1;
    long observed=(long)((diff+(diff>=0?TICKS_PER_MINUTE/2:-TICKS_PER_MINUTE/2))/TICKS_PER_MINUTE);
    if (observed < -1440 || observed > 1440) {
        puts("KAKAO_WINE_CLOCK win32=unavailable");
        return 2;
    }
    LONG bias=tzi.Bias+(state==TIME_ZONE_ID_DAYLIGHT?tzi.DaylightBias:
                        state==TIME_ZONE_ID_STANDARD?tzi.StandardBias:0);
    const int clock_consistent=observed==-bias &&
        wall-(int64_t)observed*TICKS_PER_MINUTE>=u1-INT64_C(10000000) &&
        wall-(int64_t)observed*TICKS_PER_MINUTE<=u2+INT64_C(10000000);
    const int korea_key=!lstrcmpW(dynamic.TimeZoneKeyName,L"Korea Standard Time");
    const int dst_rule=!!(tzi.DaylightDate.wMonth || tzi.StandardDate.wMonth);
    struct crt_receipt m=probe_crt(L"msvcrt.dll",u1,w,s);
    struct crt_receipt u=probe_crt(L"ucrtbase.dll",u1,w,s);

    printf("KAKAO_WINE_CLOCK win32_offset_min=%ld win32_bias_min=%ld korea_key=%d dst_rules=%d clock_consistent=%d",
           observed,(long)bias,korea_key,dst_rule,clock_consistent);
    print_crt("msvcrt",m);
    print_crt("ucrt",u);
    const int kst=clock_consistent && observed==540 && bias==-540 && !dst_rule && is_kst(m) && is_kst(u);
    printf(" kst_verified=%d\n",kst);
    if (!clock_consistent || !m.valid || !u.valid) return 2;
    if (expect_kst && !kst) return 1;
    return 0;
}

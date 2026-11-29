"""
credit_balance.py v3
──────────────────────
신용공여 잔고 추이(KOFIA FreeSIS) 엑셀 다운로드 후 차트 생성, 텔레그램 전송
- 페이지가 Angular 기반이라 숫자는 화면의 엑셀 다운로드 버튼을 직접 클릭해서 받음
- 받은 엑셀의 신용거래융자 유가증권/코스닥 컬럼으로 matplotlib 차트 생성
- 매일 오후 4시 30분 KST 텔레그램 전송 (주말, 공휴일 제외)
"""
import os, re, datetime
import requests
import openpyxl
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import matplotlib.font_manager as fm
from playwright.sync_api import sync_playwright

from kr_calendar import holiday_name, kst_today

# 수동 실행 테스트용, 휴일에도 발송
FORCE_SEND = os.environ.get("FORCE_SEND", "").lower() in ("1", "true", "yes")

URL = "https://freesis.kofia.or.kr/stat/FreeSIS.do?parentDivId=MSIS10000000000000&serviceId=STATSCU0100000070"
XLSX_PATH = "/tmp/credit_balance.xlsx"
CHART_PATH = "/tmp/chart_credit.png"
DEBUG_SHOT = "/tmp/debug_page.png"
DEBUG_DUMP = "/tmp/debug_elements.txt"

# 실패 시 후보가 될 만한 요소들을 텍스트로 그대로 긁어오는 JS, 스크린샷보다 훨씬 정확함
DUMP_JS = """
() => {
    const els = Array.from(document.querySelectorAll(
        'img, button, a, i, [role="button"], span[class*="ico"], div[class*="btn"], div[class*="excel" i]'
    ));
    return els.map(el => {
        const cls = (el.className && typeof el.className === 'string') ? el.className : '';
        const title = el.title || '';
        const alt = el.getAttribute('alt') || '';
        const aria = el.getAttribute('aria-label') || '';
        const src = el.getAttribute('src') || '';
        const text = (el.innerText || '').trim().slice(0, 15);
        if (!cls && !title && !alt && !aria && !src && !text) return null;
        return `${el.tagName}|cls=${cls}|title=${title}|alt=${alt}|aria=${aria}|src=${src}|text=${text}`;
    }).filter(Boolean).slice(0, 120).join('\\n');
}
"""

# 엑셀 다운로드 버튼 후보 셀렉터, 위에서부터 순서대로 시도
# 실제 버튼의 title 속성은 "EXCEL저장" (영문 EXCEL) 이었음, 확인 완료
EXCEL_BUTTON_SELECTORS = [
    "[title='EXCEL저장']",
    "[title*='EXCEL']",
    "[title*='excel' i]",
    "[title*='엑셀']",
    "[aria-label*='엑셀']",
    "[alt*='엑셀']",
    "img[src*='excel']",
    "img[src*='xls']",
    "[class*='excel']",
    "[class*='Excel']",
    "button:has-text('엑셀')",
    "a:has-text('엑셀')",
]


# ── 조회기간 변경 ────────────────────────────────────────────────────────

def set_period_6months(page):
    """조회기간을 6개월로 바꾸고 조회 버튼 클릭, 실패하면 기본 기간으로 진행"""
    try:
        # title 속성이 콤보박스마다 일정하지 않아서, 현재 표시값으로 대상을 찾음
        combos = page.locator("div.cl-combobox")
        target = None
        for i in range(combos.count()):
            c = combos.nth(i)
            try:
                if "개월" in c.inner_text():
                    target = c
                    break
            except Exception:
                continue

        if target is None:
            send_text("조회기간 콤보박스를 못 찾음, 기본 기간으로 진행")
            return

        target.click()
        page.wait_for_timeout(800)
        page.get_by_text("6개월", exact=True).first.click(timeout=10000)
        page.wait_for_timeout(500)

        page.get_by_text("조회", exact=True).first.click(timeout=10000)
        page.wait_for_load_state("networkidle", timeout=15000)
        page.wait_for_timeout(2500)

        selected = target.inner_text().strip()
        print(f"조회기간 선택값: {selected}")
        if "6개월" not in selected:
            send_text(f"조회기간이 6개월로 안 바뀜, 현재값: {selected}")
    except Exception as e:
        print(f"[조회기간 변경 실패, 기본 기간으로 진행] {e}")
        send_text(f"조회기간 6개월 변경 실패, 기본 기간으로 진행함: {e}")


# ── 엑셀 다운로드 ────────────────────────────────────────────────────────

def download_excel() -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1400, "height": 1200})
        # FreeSIS가 가끔 느려서 30초 안에 안 열림 → 60초씩 최대 3번 시도
        for attempt in range(3):
            try:
                # networkidle은 사이트가 통신을 계속하면 영영 안 끝날 수 있어 뼈대만 뜨면 진행
                page.goto(URL, wait_until="domcontentloaded", timeout=60000)
                try:
                    page.wait_for_load_state("networkidle", timeout=15000)
                except Exception:
                    pass
                break
            except Exception as e:
                print(f"[FreeSIS 접속 {attempt + 1}회 실패] {e}")
                if attempt == 2:
                    raise
                page.wait_for_timeout(15000)
        page.wait_for_timeout(3000)  # 데이터 로딩 대기

        set_period_6months(page)

        # 버튼이 늦게 뜰 수 있어서 1초 간격으로 최대 10번 재시도
        button = None
        for _ in range(10):
            for sel in EXCEL_BUTTON_SELECTORS:
                loc = page.locator(sel)
                if loc.count() > 0 and loc.first.is_visible():
                    button = loc.first
                    break
            if button:
                break
            page.wait_for_timeout(1000)

        if button is None:
            dump = page.evaluate(DUMP_JS)
            with open(DEBUG_DUMP, "w", encoding="utf-8") as f:
                f.write(dump)
            page.screenshot(path=DEBUG_SHOT, full_page=True)
            browser.close()
            raise RuntimeError("엑셀 다운로드 버튼을 찾지 못함")

        with page.expect_download(timeout=20000) as download_info:
            button.click()
        download_info.value.save_as(XLSX_PATH)
        browser.close()


# ── 엑셀 파싱 ────────────────────────────────────────────────────────────

def parse_xlsx() -> tuple:
    wb = openpyxl.load_workbook(XLSX_PATH, data_only=True)
    ws = wb.active

    rows = []
    date_pattern = re.compile(r"\d{4}/\d{2}/\d{2}")
    for row in ws.iter_rows(values_only=True):
        if not row or not row[0] or not date_pattern.match(str(row[0])):
            continue
        d = datetime.datetime.strptime(str(row[0]), "%Y/%m/%d").date()
        yga = int(str(row[2]).replace(",", ""))      # 신용거래융자 유가증권
        kosdaq = int(str(row[3]).replace(",", ""))   # 신용거래융자 코스닥
        rows.append((d, yga, kosdaq))

    rows.sort(key=lambda x: x[0])
    dates = [r[0] for r in rows]
    yga_vals = [r[1] for r in rows]
    kosdaq_vals = [r[2] for r in rows]
    return dates, yga_vals, kosdaq_vals


# ── 차트 생성 ────────────────────────────────────────────────────────────

def setup_korean_font():
    font_path = "/usr/share/fonts/truetype/nanum/NanumGothic.ttf"
    if os.path.exists(font_path):
        fm.fontManager.addfont(font_path)
        plt.rcParams["font.family"] = fm.FontProperties(fname=font_path).get_name()
    plt.rcParams["axes.unicode_minus"] = False


def plot_combined(dates: list, panels: list, path: str):
    """panels: [(제목, 값 리스트), ...] 를 위아래로 쌓은 차트 한 장
    시장별 잔고 규모 차이가 커서 한 축에 겹치지 않고 칸마다 자기 눈금 사용"""
    fig, axes = plt.subplots(len(panels), 1, figsize=(9, 4.6 * len(panels)), sharex=True)
    for ax, (title, values) in zip(axes, panels):
        ax.plot(dates, values, color="#8B2FC9", linewidth=1.8)
        ax.set_ylim(min(values) * 0.9, max(values) * 1.05)
        ax.set_title(title, loc="left", fontsize=11, fontweight="bold", pad=8)
        ax.grid(axis="y", color="#e5e5e5", linewidth=0.8)
        ax.spines[["top", "right", "left"]].set_visible(False)
        ax.spines["bottom"].set_color("#dddddd")
        ax.yaxis.set_major_formatter(lambda x, _: f"{int(x):,}")
        ax.tick_params(length=0, labelsize=8)
    axes[-1].xaxis.set_major_locator(mdates.AutoDateLocator())
    axes[-1].xaxis.set_major_formatter(mdates.DateFormatter("%Y%m%d"))
    plt.setp(axes[-1].get_xticklabels(), rotation=90)
    fig.tight_layout(h_pad=2.5)
    fig.savefig(path, dpi=150, facecolor="white")
    plt.close(fig)


# ── 텔레그램 전송 ────────────────────────────────────────────────────────

def send_photo(path: str, caption: str = ""):
    token = os.environ.get("TELEGRAM_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("[Telegram] 환경변수 TELEGRAM_TOKEN 또는 TELEGRAM_CHAT_ID 미설정")
        return
    url = f"https://api.telegram.org/bot{token}/sendPhoto"
    with open(path, "rb") as f:
        resp = requests.post(
            url, data={"chat_id": chat_id, "caption": caption}, files={"photo": f}, timeout=30
        )
    if not resp.ok:
        print(f"[Telegram] 전송 실패: {resp.text[:200]}")


def send_text(text: str):
    token = os.environ.get("TELEGRAM_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for i in range(0, len(text), 3500):
        requests.post(url, data={"chat_id": chat_id, "text": text[i:i + 3500]}, timeout=15)


CACHE_CSV = "data/credit_balance.csv"  # 성공할 때마다 저장, 협회 사이트가 막히면 이걸로 차트


def site_status() -> str:
    """ok / maintenance(점검 공지) / unreachable(접속 안 됨)"""
    for attempt in range(2):
        try:
            r = requests.get(URL, headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
            body = r.content.decode("utf-8", "ignore")
            if "서비스 중단 안내" in body or "Scheduled maintenance" in body:
                return "maintenance"
            return "ok"
        except Exception as e:
            print(f"[FreeSIS 사전 확인 {attempt + 1}회 실패] {e}")
    return "unreachable"


def save_cache(dates, yga_vals, kosdaq_vals):
    os.makedirs(os.path.dirname(CACHE_CSV), exist_ok=True)
    with open(CACHE_CSV, "w", encoding="utf-8") as f:
        f.write("date,kospi,kosdaq\n")
        for d, a, b in zip(dates, yga_vals, kosdaq_vals):
            f.write(f"{d.isoformat()},{a},{b}\n")


def load_cache():
    if not os.path.exists(CACHE_CSV):
        return None
    dates, a, b = [], [], []
    with open(CACHE_CSV, encoding="utf-8") as f:
        next(f)
        for line in f:
            d, x, y = line.strip().split(",")
            dates.append(datetime.date.fromisoformat(d)); a.append(int(x)); b.append(int(y))
    return (dates, a, b) if dates else None


def main():
    today = kst_today()
    off = holiday_name(today)
    if off and not FORCE_SEND:
        print(f"{today} {off}이라 전송 생략")
        return

    status = site_status()
    if status != "ok":
        why = "전산 점검 중" if status == "maintenance" else "접속이 안 돼서"
        cached = load_cache()
        if not cached:
            send_text(f"신용잔고: 금융투자협회 FreeSIS가 {why} 오늘은 보내지 못했어요. "
                      "사이트가 다시 열리면 다음 실행부터 자동으로 와요.")
            print(f"FreeSIS {status}, 저장본 없음 → 안내만 보냄")
            return
        dates, yga_vals, kosdaq_vals = cached
        setup_korean_font()
        plot_combined(dates, [("신용거래융자 · 유가증권", yga_vals), ("신용거래융자 · 코스닥", kosdaq_vals)],
                      CHART_PATH)
        send_photo(CHART_PATH, caption=(
            f"신용거래융자 유가증권 · 코스닥 {dates[0]:%Y/%m/%d} ~ {dates[-1]:%Y/%m/%d}\n"
            f"⚠️ 금융투자협회 FreeSIS가 {why} 마지막 저장본({dates[-1]:%m/%d})으로 보냈어요"))
        print(f"FreeSIS {status} → 저장본으로 발송")
        return

    print("엑셀 다운로드 중...")
    try:
        download_excel()
        dates, yga_vals, kosdaq_vals = parse_xlsx()
        save_cache(dates, yga_vals, kosdaq_vals)
    except Exception as e:
        send_text(f"신용잔고 캡처 실패: {e}")
        if os.path.exists(DEBUG_DUMP):
            with open(DEBUG_DUMP, encoding="utf-8") as f:
                send_text(f.read())
        if os.path.exists(DEBUG_SHOT):
            send_photo(DEBUG_SHOT, caption="실패 시점 화면")
        raise

    print(f"데이터 {len(dates)}건 확보, 차트 생성 중...")
    setup_korean_font()
    plot_combined(
        dates,
        [("신용거래융자 · 유가증권", yga_vals), ("신용거래융자 · 코스닥", kosdaq_vals)],
        CHART_PATH,
    )

    latest = dates[-1]
    start = dates[0].strftime("%Y/%m/%d")
    end = latest.strftime("%Y/%m/%d")

    # 실행이 밀리거나 공휴일이라 데이터가 안 올라온 경우를 캡션에 그대로 표기
    gap = (kst_today() - latest).days
    if gap <= 0:
        note = ""
    elif gap == 1:
        note = " (전일자 기준)"
    else:
        note = f" (최신 데이터 {gap}일 전)"

    send_photo(CHART_PATH, caption=f"신용거래융자 유가증권 · 코스닥 {start} ~ {end}{note}")
    print("완료")


if __name__ == "__main__":
    main()

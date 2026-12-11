"""
credit_balance.py v4
──────────────────────
신용공여 잔고 추이 → 차트 → 텔레그램
- 2026-12: 금융투자협회 FreeSIS가 해외 서버(GitHub) 접속을 막아서
  공공데이터포털 '금융위원회_금융투자협회종합통계정보' API(신용공여잔고추이)로 바꿈
- 인증키: GitHub Secret DATA_GO_KR_KEY (data.go.kr에서 무료 발급)
- API는 다음 영업일 오후 1시 이후 갱신이라 보통 전일자까지 나옴
- 평일 16:30 KST 텔레그램 전송 (주말, 공휴일 제외)
"""
import os, datetime
from urllib.parse import unquote
import requests
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import matplotlib.font_manager as fm

from kr_calendar import holiday_name, kst_today

# 수동 실행 테스트용, 휴일에도 발송
FORCE_SEND = os.environ.get("FORCE_SEND", "").lower() in ("1", "true", "yes")

API_URL = ("https://apis.data.go.kr/1160100/service/GetKofiaStatisticsInfoService"
           "/getGrantingOfCreditBalanceInfo")
CHART_PATH = os.environ.get("CHART_PATH", "/tmp/chart_credit.png")
PERIOD_DAYS = 183  # 6개월


# ── 데이터 받기 ──────────────────────────────────────────────────────────

def service_key() -> str:
    key = os.environ.get("DATA_GO_KR_KEY", "").strip()
    if not key:
        raise RuntimeError("DATA_GO_KR_KEY 미설정 (공공데이터포털 인증키)")
    # 포털의 '인코딩' 키를 넣어도 되게 한 번 풀어줌
    return unquote(key)


def fetch_api() -> tuple:
    """최근 6개월 신용거래융자 (날짜, 유가증권, 코스닥), 단위 백만원"""
    begin = (kst_today() - datetime.timedelta(days=PERIOD_DAYS)).strftime("%Y%m%d")
    params = {"serviceKey": service_key(), "resultType": "json",
              "numOfRows": 500, "pageNo": 1, "beginBasDt": begin}
    last_err = None
    for attempt in range(3):
        try:
            r = requests.get(API_URL, params=params, timeout=30)
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
            try:
                data = r.json()
            except ValueError:
                # 인증키 오류 등은 XML로 옴
                raise RuntimeError(f"응답이 JSON이 아님: {r.text[:300]}")
            header = data["response"]["header"]
            if header.get("resultCode") != "00":
                raise RuntimeError(f"API 오류 {header.get('resultCode')}: {header.get('resultMsg')}")
            items = data["response"]["body"].get("items") or {}
            items = items.get("item", []) if isinstance(items, dict) else items
            if isinstance(items, dict):
                items = [items]
            break
        except Exception as e:
            last_err = e
            print(f"[API {attempt + 1}회 실패] {e}")
    else:
        raise last_err

    rows = {}
    for it in items:
        try:
            d = datetime.datetime.strptime(str(it["basDt"]), "%Y%m%d").date()
            rows[d] = (float(it["crdTrFingScrs"]), float(it["crdTrFingKosdaq"]))
        except (KeyError, ValueError, TypeError):
            continue
    if not rows:
        raise RuntimeError("API 응답에 데이터가 없음")

    dates = sorted(rows)
    yga = [rows[d][0] for d in dates]
    kosdaq = [rows[d][1] for d in dates]
    # 협회 화면 기준(백만원)에 맞춤: 원 단위로 오면 백만원으로 환산
    scale = 1_000_000 if max(yga) > 1e10 else 1
    yga = [round(v / scale) for v in yga]
    kosdaq = [round(v / scale) for v in kosdaq]
    print(f"API {len(dates)}건 ({dates[0]} ~ {dates[-1]}), 단위 환산 ÷{scale}")
    return dates, yga, kosdaq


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


CACHE_CSV = "data/credit_balance.csv"  # 성공할 때마다 저장, API가 실패하면 이걸로 차트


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
            dates.append(datetime.date.fromisoformat(d)); a.append(int(float(x))); b.append(int(float(y)))
    return (dates, a, b) if dates else None


def main():
    today = kst_today()
    off = holiday_name(today)
    if off and not FORCE_SEND:
        print(f"{today} {off}이라 전송 생략")
        return

    setup_korean_font()
    try:
        dates, yga_vals, kosdaq_vals = fetch_api()
        save_cache(dates, yga_vals, kosdaq_vals)
        warn = ""
    except Exception as e:
        print(f"[API 실패] {e}")
        cached = load_cache()
        if not cached:
            send_text(f"신용잔고: 공공데이터포털 API에서 못 받아와서 오늘은 보내지 못했어요.\n({e})")
            return
        dates, yga_vals, kosdaq_vals = cached
        warn = f"\n⚠️ API에서 못 받아와서 마지막 저장본({dates[-1]:%m/%d})으로 보냈어요"

    plot_combined(
        dates,
        [("신용거래융자 · 유가증권 (백만원)", yga_vals), ("신용거래융자 · 코스닥 (백만원)", kosdaq_vals)],
        CHART_PATH,
    )

    latest = dates[-1]
    gap = (today - latest).days
    note = "" if gap <= 0 else " (전일자 기준)" if gap == 1 else f" (최신 데이터 {gap}일 전)"
    send_photo(CHART_PATH, caption=(
        f"신용거래융자 유가증권 · 코스닥 {dates[0]:%Y/%m/%d} ~ {latest:%Y/%m/%d}{note}{warn}"))
    print("완료")


if __name__ == "__main__":
    main()

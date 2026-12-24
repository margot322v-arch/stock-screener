"""장중에 추천 5종목의 현재가 등을 1분마다 조회해 live 브랜치의 live.json 으로 저장합니다.
시세 조회만 하며 주문 기능은 없습니다.
  python live.py          : 한 번만 조회
  python live.py --loop   : 장 마감(15:40)까지, 또는 최대 5시간 40분 동안 1분마다 반복
"""
import os
import sys
import json
import time
import shutil
import subprocess
import datetime as dt

import requests

import screener as sc

TOKEN_FILE = ".kis_token.json"  # 저장소에 올리지 않고 Actions 캐시에만 보관합니다
PUB_DIR = "/tmp/pub"
INTERVAL = 60                    # 조회 간격(초)
MAX_RUN_SEC = 340 * 60           # 깃허브 작업 한도(6시간) 안에서 끝내기 위한 상한


def kst_now():
    return dt.datetime.utcnow() + dt.timedelta(hours=9)


def cached_token():
    try:
        with open(TOKEN_FILE, encoding="utf-8") as fp:
            d = json.load(fp)
        exp = dt.datetime.strptime(d["expired"], "%Y-%m-%d %H:%M:%S")
        if exp - kst_now() > dt.timedelta(minutes=30):
            return d["token"]
    except Exception:
        pass
    return None


def issue_token():
    # 토큰을 새로 받을 때마다 한국투자증권에서 알림톡이 오기 때문에, 캐시를 써서 최소한으로 받습니다.
    r = requests.post(
        sc.BASE + "/oauth2/tokenP",
        json={"grant_type": "client_credentials", "appkey": sc.APP_KEY, "appsecret": sc.APP_SECRET},
        timeout=20,
    )
    if r.status_code != 200:
        sc.log("토큰 발급 실패. HTTP", r.status_code)
        sys.exit(1)
    j = r.json()
    with open(TOKEN_FILE, "w", encoding="utf-8") as fp:
        json.dump({"token": j["access_token"], "expired": j.get("access_token_token_expired", "")}, fp)
    return j["access_token"]


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as fp:
            return json.load(fp)
    except Exception:
        return default


def avg_volume(code, now):
    """오늘 이전에 끝난 최근 20거래일 평균 거래량"""
    today = now.strftime("%Y%m%d")
    _, rows = sc.fetch_chart(code, now.date())
    rows = sorted(
        [r for r in rows if r.get("stck_bsop_date") and r["stck_bsop_date"] < today],
        key=lambda r: r["stck_bsop_date"],
    )
    vols = [sc.to_num(r.get("acml_vol")) for r in rows][-20:]
    return sum(vols) / len(vols) if len(vols) >= 10 else 0


def quote(code):
    j = sc.call(
        "/uapi/domestic-stock/v1/quotations/inquire-price",
        "FHKST01010100",
        {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code},
    )
    return (j or {}).get("output", {}) or {}


_first_publish = True


def publish():
    """live.json 을 live 브랜치에 덮어씁니다(기록이 쌓이지 않도록 매번 1개 커밋만 유지)."""
    global _first_publish
    token = os.environ.get("GH_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not (token and repo):
        return
    os.makedirs(PUB_DIR, exist_ok=True)
    shutil.copy("live.json", os.path.join(PUB_DIR, "live.json"))

    def git(*args):
        return subprocess.run(["git"] + list(args), cwd=PUB_DIR, capture_output=True, text=True)

    if not os.path.exists(os.path.join(PUB_DIR, ".git")):
        git("init", "-q")
        git("checkout", "-q", "-b", "live")
    git("add", "live.json")
    ident = ["-c", "user.name=screener-bot", "-c", "user.email=screener-bot@users.noreply.github.com"]
    if _first_publish:
        git(*ident, "commit", "-q", "-m", "live")
        _first_publish = False
    else:
        git(*ident, "commit", "-q", "--amend", "-m", "live")
    r = git("push", "-q", "-f", "https://x-access-token:%s@github.com/%s.git" % (token, repo), "live")
    if r.returncode != 0:
        sc.log("live 브랜치 저장 실패 (코드 %s)" % r.returncode)  # 토큰이 노출되지 않도록 상세 출력은 생략


def main():
    if not sc.APP_KEY or not sc.APP_SECRET:
        sc.log("KIS_APP_KEY / KIS_APP_SECRET 이 설정되어 있지 않습니다.")
        sys.exit(1)
    loop = "--loop" in sys.argv
    sc.TOKEN = cached_token() or issue_token()

    data = load_json("docs/data.json", {})
    picks = [] if data.get("sample") else data.get("items", [])
    hist = load_json("docs/history.json", [])
    pick_codes = {it["code"] for it in picks}
    hist_codes = []
    for h in hist[-6:]:
        for x in h.get("items", []):
            if x["code"] not in pick_codes and x["code"] not in hist_codes:
                hist_codes.append(x["code"])

    started = time.time()
    avgs, news, hist_prices = {}, {}, {}
    i, zero_runs, fail_runs = 0, 0, 0

    while True:
        t0 = time.time()
        now = kst_now()
        out = {"updated": now.strftime("%Y-%m-%d %H:%M"), "items": {}, "hist": {}}

        for it in picks:
            code = it["code"]
            o = quote(code)
            price = int(sc.to_num(o.get("stck_prpr")))
            if price <= 0:
                continue
            if code not in avgs:
                avgs[code] = avg_volume(code, now)
            vol = sc.to_num(o.get("acml_vol"))
            item = {
                "price": price,
                "chg": round(sc.to_num(o.get("prdy_ctrt")), 1),
                "volx": round(vol / avgs[code], 1) if avgs[code] else None,
                "vol": int(vol),
                "val": int(round(sc.to_num(o.get("acml_tr_pbmn")) / 1e8)),
            }
            item.update({k: v for k, v in sc.quote_fields(o).items() if v is not None})
            if i % 10 == 0:  # 뉴스는 10분에 한 번만 새로 가져옴
                n = sc.fetch_news(it.get("name", ""))
                if n:
                    news[code] = n
            if news.get(code):
                item["news"] = news[code]
            out["items"][code] = item

        if i % 5 == 0:  # 지난 추천 종목 현재가는 5분에 한 번
            for code in hist_codes:
                p = int(sc.to_num(quote(code).get("stck_prpr")))
                if p > 0:
                    hist_prices[code] = p
        out["hist"] = dict(hist_prices)
        for code, item in out["items"].items():
            out["hist"][code] = item["price"]

        with open("live.json", "w", encoding="utf-8") as fp:
            json.dump(out, fp, ensure_ascii=False)
        publish()
        sc.log("%s 저장: 종목 %d개" % (out["updated"], len(out["items"])))
        i += 1

        if not loop:
            break
        # 토큰 문제 등으로 조회가 계속 실패하면 토큰을 새로 받음
        fail_runs = fail_runs + 1 if (picks and not out["items"]) else 0
        if fail_runs >= 3:
            sc.TOKEN = issue_token()
            fail_runs = 0
        # 장이 열리는 시각인데 거래량이 계속 0이면 휴장일로 보고 종료
        minutes = now.hour * 60 + now.minute
        if picks and out["items"] and minutes >= 9 * 60 + 20 and all(v["vol"] == 0 for v in out["items"].values()):
            zero_runs += 1
        else:
            zero_runs = 0
        if zero_runs >= 3:
            sc.log("거래량이 0이라 휴장일로 보고 종료합니다.")
            break
        if minutes >= 15 * 60 + 40:
            sc.log("장 마감 시각이 지나 종료합니다.")
            break
        if time.time() - started > MAX_RUN_SEC:
            sc.log("실행 시간 상한에 도달해 종료합니다. 다음 실행이 이어받습니다.")
            break
        time.sleep(max(5, INTERVAL - (time.time() - t0)))


if __name__ == "__main__":
    main()

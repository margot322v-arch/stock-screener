"""장중에 5개 종목의 현재가·등락률·누적 거래량을 조회해 live.json 으로 저장합니다.
시세 조회만 하며 주문 기능은 없습니다. (screener.py 의 공통 함수를 재사용)"""
import os
import sys
import json
import datetime as dt

import requests

import screener as sc

TOKEN_FILE = ".kis_token.json"  # 저장소에 올리지 않고 Actions 캐시에만 보관합니다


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
    # 토큰을 새로 받을 때마다 한국투자증권에서 알림톡이 오기 때문에, 하루 1~2번만 받도록 캐시를 씁니다.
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


def main():
    if not sc.APP_KEY or not sc.APP_SECRET:
        sc.log("KIS_APP_KEY / KIS_APP_SECRET 이 설정되어 있지 않습니다.")
        sys.exit(1)
    sc.TOKEN = cached_token() or issue_token()

    with open("docs/data.json", encoding="utf-8") as fp:
        data = json.load(fp)
    now = kst_now()
    today = now.strftime("%Y%m%d")
    out = {"updated": now.strftime("%Y-%m-%d %H:%M"), "items": {}}

    if not data.get("sample"):
        for it in data.get("items", []):
            code = it["code"]
            j = sc.call(
                "/uapi/domestic-stock/v1/quotations/inquire-price",
                "FHKST01010100",
                {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code},
            )
            if not j:
                continue
            o = j.get("output", {}) or {}
            price = int(sc.to_num(o.get("stck_prpr")))
            if price <= 0:
                continue
            vol = sc.to_num(o.get("acml_vol"))
            # 20일 평균 거래량: 오늘 이전에 끝난 거래일 기준
            _, rows = sc.fetch_chart(code, now.date())
            rows = sorted(
                [r for r in rows if r.get("stck_bsop_date") and r["stck_bsop_date"] < today],
                key=lambda r: r["stck_bsop_date"],
            )
            vols = [sc.to_num(r.get("acml_vol")) for r in rows][-20:]
            avg = sum(vols) / len(vols) if len(vols) >= 10 else 0
            out["items"][code] = {
                "price": price,
                "chg": round(sc.to_num(o.get("prdy_ctrt")), 1),
                "volx": round(vol / avg, 1) if avg else None,
                "vol": int(vol),
                "val": int(round(sc.to_num(o.get("acml_tr_pbmn")) / 1e8)),
            }
            out["items"][code].update({k: v for k, v in sc.quote_fields(o).items() if v is not None})
            news = sc.fetch_news(it.get("name", ""))
            if news:
                out["items"][code]["news"] = news

    # 지난 추천 종목의 현재가 (최근 6회 추천분)
    out["hist"] = {}
    try:
        with open("docs/history.json", encoding="utf-8") as fp:
            hist = json.load(fp)
    except Exception:
        hist = []
    for h in hist[-6:]:
        for x in h.get("items", []):
            code = x["code"]
            if code in out["hist"]:
                continue
            if code in out["items"]:
                out["hist"][code] = out["items"][code]["price"]
                continue
            j = sc.call(
                "/uapi/domestic-stock/v1/quotations/inquire-price",
                "FHKST01010100",
                {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code},
            )
            p = int(sc.to_num(((j or {}).get("output") or {}).get("stck_prpr")))
            if p > 0:
                out["hist"][code] = p

    with open("live.json", "w", encoding="utf-8") as fp:
        json.dump(out, fp, ensure_ascii=False)
    sc.log("live.json 저장:", out["updated"], list(out["items"].keys()))


if __name__ == "__main__":
    main()

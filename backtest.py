"""과거 데이터로 '점수가 높은 종목이 실제로 다음 날부터 올랐는지' 확인하는 시험입니다.

방법: 매 거래일 장 마감 후 screener.py 와 같은 조건·점수를 적용 -> 다음 거래일 시가에 사서
      1일 / 3일 / 5일 뒤 종가에 판 것으로 가정하고 수익률을 비교합니다. 주문 기능은 없습니다.
주의: 대상 종목은 '지금 거래가 활발한 종목'이라 과거에도 잘 올랐을 가능성이 섞여 있습니다.
"""
import os
import sys
import json
import statistics
import datetime as dt

import screener as sc
import live

COST = 0.3          # 매수·매도 세금과 수수료 합계(%) 가정치
HORIZONS = (1, 3, 5)
WINDOWS = (3, 5, 10, 20)   # 수급을 확인하는 기간(거래일)


# ---------------------------------------------------------------- 과거 데이터 받기
def fetch_history(code, today, loops=8):
    """종목별 투자자매매동향(일별) 한 가지 API 로 시가·종가·거래량·수급을 함께 받습니다."""
    rows = {}
    d = today
    for _ in range(loops):
        j = sc.call(
            "/uapi/domestic-stock/v1/quotations/investor-trade-by-stock-daily",
            "FHPTJ04160001",
            {
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_INPUT_ISCD": code,
                "FID_INPUT_DATE_1": d.strftime("%Y%m%d"),
                "FID_ORG_ADJ_PRC": "",
                "FID_ETC_CLS_CODE": "",
            },
        )
        out2 = [r for r in ((j or {}).get("output2", []) or []) if r.get("stck_bsop_date")]
        if not out2:
            break
        before = len(rows)
        for r in out2:
            rows[r["stck_bsop_date"]] = r
        oldest = min(r["stck_bsop_date"] for r in out2)
        if len(rows) == before:
            break
        d = dt.datetime.strptime(oldest, "%Y%m%d").date() - dt.timedelta(days=1)
        if len(rows) >= 260:
            break
    return [rows[k] for k in sorted(rows)]


# ---------------------------------------------------------------- 한 종목의 모든 날짜 평가
def evaluate_stock(code, rows):
    """각 거래일 t 에서 (점수, 조건 통과 여부, 이후 수익률)을 계산해 목록으로 돌려줍니다."""
    n = len(rows)
    if n < 70:
        return []
    op = [sc.to_num(r.get("stck_oprc")) for r in rows]
    cl = [sc.to_num(r.get("stck_clpr")) for r in rows]
    vo = [sc.to_num(r.get("acml_vol")) for r in rows]
    va = [sc.to_num(r.get("acml_tr_pbmn")) for r in rows]
    fo = [round(sc.to_num(r.get("frgn_ntby_tr_pbmn")) / 100.0) for r in rows]
    io = [round(sc.to_num(r.get("orgn_ntby_tr_pbmn")) / 100.0) for r in rows]
    dates = [r["stck_bsop_date"] for r in rows]
    res = []
    for t in range(60, n - max(HORIZONS) - 1):
        entry = op[t + 1]
        if entry <= 0 or cl[t] <= 0 or cl[t - 1] <= 0:
            continue
        rets = {h: (cl[t + h] / entry - 1) * 100.0 for h in HORIZONS if cl[t + h] > 0}
        if len(rets) != len(HORIZONS):
            continue
        rec = {"code": code, "date": dates[t], "rets": rets, "passed": False, "score": None, "win": {}, "str5": None}
        f5, i5 = fo[t - 4:t + 1], io[t - 4:t + 1]
        avg_vol = sum(vo[t - 20:t]) / 20.0
        base_ok = avg_vol > 0 and vo[t] / avg_vol >= 1.5 and sum(va[t - 19:t + 1]) / 20.0 >= 5e9
        if base_ok:
            closes0 = cl[:t + 1]
            ma0, rsi0 = sc.ma_state(closes0), sc.rsi14(closes0)
            if ma0 is not None and rsi0 is not None and ma0 != "20일선 아래" and rsi0 < 80:
                for w in WINDOWS:
                    rec["win"][w] = sum(fo[t - w + 1:t + 1]) > 0 and sum(io[t - w + 1:t + 1]) > 0
                rec["win"]["5+20"] = rec["win"][5] and (sum(fo[t - 19:t + 1]) + sum(io[t - 19:t + 1]) > 0)
                v5 = sum(va[t - 4:t + 1]) / 1e8
                rec["str5"] = (sum(f5) + sum(i5)) / v5 * 100.0 if v5 > 0 else None
        if base_ok and sum(f5) > 0 and sum(i5) > 0:
            closes = cl[:t + 1]
            rsi, macd = sc.rsi14(closes), sc.macd_state(closes)
            bb, ma = sc.bollinger_pct(closes), sc.ma_state(closes)
            if None not in (rsi, macd, bb, ma) and ma != "20일선 아래" and rsi < 80:
                item = {
                    "f": f5, "i": i5, "volx": vo[t] / avg_vol, "rsi": int(round(rsi)), "macd": macd,
                    "bb": int(round(bb)), "ma": ma,
                    "chg": (cl[t] / cl[t - 1] - 1) * 100.0, "ret5": (cl[t] / cl[t - 5] - 1) * 100.0,
                    "f20": sum(fo[t - 19:t + 1]), "i20": sum(io[t - 19:t + 1]),
                }
                rec["passed"] = True
                rec["score"] = sc.score(item)[0]
        res.append(rec)
    return res


# ---------------------------------------------------------------- 통계
def stats(recs):
    out = {"n": len(recs)}
    for h in HORIZONS:
        xs = [r["rets"][h] for r in recs]
        if not xs:
            out[h] = None
            continue
        out[h] = {
            "mean": round(statistics.mean(xs), 2),
            "median": round(statistics.median(xs), 2),
            "win": round(sum(1 for x in xs if x > COST) / len(xs) * 100, 1),
            "net": round(statistics.mean(xs) - COST, 2),
        }
    return out


def summarize(all_recs):
    passed = [r for r in all_recs if r["passed"]]
    groups = {
        "전체 종목(기준선)": all_recs,
        "조건 통과": passed,
        "점수 80 이상": [r for r in passed if r["score"] >= 80],
        "점수 60~79": [r for r in passed if 60 <= r["score"] < 80],
        "점수 60 미만": [r for r in passed if r["score"] < 60],
    }
    # 매일 점수 상위 5개만 골랐을 때
    by_day = {}
    for r in passed:
        by_day.setdefault(r["date"], []).append(r)
    top5 = []
    for d, lst in by_day.items():
        lst.sort(key=lambda r: -r["score"])
        top5.extend(lst[:5])
    groups["매일 상위 5개"] = top5
    result = {k: stats(v) for k, v in groups.items()}
    result_win = {}
    for w in WINDOWS:
        result_win["외국인·기관 %d일 누적 모두 순매수" % w] = stats([r for r in all_recs if r["win"].get(w)])
    result_win["5일 동반 순매수 + 20일 합산도 플러스 (현재 기준)"] = stats([r for r in all_recs if r["win"].get("5+20")])
    strs = sorted(r["str5"] for r in passed if r["str5"] is not None)
    result_str = {}
    if len(strs) >= 30:
        c1, c2 = strs[len(strs) // 3], strs[2 * len(strs) // 3]
        low = [r for r in passed if r["str5"] is not None and r["str5"] < c1]
        mid = [r for r in passed if r["str5"] is not None and c1 <= r["str5"] < c2]
        high = [r for r in passed if r["str5"] is not None and r["str5"] >= c2]
        result_str = {"수급 강도 낮음 (%.1f%% 미만)" % c1: stats(low), "수급 강도 중간": stats(mid), "수급 강도 높음 (%.1f%% 이상)" % c2: stats(high)}
    dates = sorted({r["date"] for r in all_recs})
    result["__win"], result["__str"] = result_win, result_str
    return result, {"days": len(dates), "from": dates[0] if dates else None, "to": dates[-1] if dates else None, "pick_days": len(by_day)}


def _table(title, groups):
    lines = ["", title, "", "| 구분 | 건수 | 1일 평균 | 1일 승률 | 3일 평균 | 3일 승률 | 5일 평균 | 5일 승률 |", "|---|---|---|---|---|---|---|---|"]
    for name, s in groups.items():
        def c(h, k):
            return "-" if not s.get(h) else s[h][k]
        lines.append("| %s | %s | %s | %s | %s | %s | %s | %s |" % (name, s["n"], c(1, "mean"), c(1, "win"), c(3, "mean"), c(3, "win"), c(5, "mean"), c(5, "win")))
    return lines


def render(result, info):
    main = {k: v for k, v in result.items() if not k.startswith("__")}
    lines = ["점수 검증 결과 (기간 %s ~ %s, 거래일 %s일, 추천이 나온 날 %s일)" % (info["from"], info["to"], info["days"], info["pick_days"]),
             "가정: 다음 거래일 시가에 사서 1/3/5일 뒤 종가에 판 경우. 평균은 비용 차감 전 수익률(%%), 승률은 비용(%.1f%%)을 넘게 오른 비율(%%)" % COST]
    lines += _table("1) 점수 구간별", main)
    if result.get("__win"):
        lines += _table("2) 수급을 몇 일 동안 확인할 때 가장 나은가 (거래량·20일선·RSI 조건은 모두 같음)", result["__win"])
    if result.get("__str"):
        lines += _table("3) 조건 통과 종목을 '5일 순매수금 / 5일 거래대금' 비율로 3등분", result["__str"])
    return "\n".join(lines)


# ---------------------------------------------------------------- 실행
def main():
    if not sc.APP_KEY or not sc.APP_SECRET:
        sc.log("KIS_APP_KEY / KIS_APP_SECRET 이 설정되어 있지 않습니다.")
        sys.exit(1)
    sc.TOKEN = live.cached_token() or live.issue_token()
    today = (dt.datetime.utcnow() + dt.timedelta(hours=9)).date()
    cands = sc.collect_candidates()
    sc.log("대상 종목 수:", len(cands))
    all_recs, lens, errors = [], [], 0
    for n, code in enumerate(cands, 1):
        try:
            rows = fetch_history(code, today)
            lens.append(len(rows))
            if n <= 3:
                sc.log("  예시 %s: 받은 일수 %d, 최근일 %s" % (code, len(rows), rows[-1]["stck_bsop_date"] if rows else "-"))
            all_recs.extend(evaluate_stock(code, rows))
        except Exception as e:  # 한 종목에서 오류가 나도 나머지는 계속
            errors += 1
            if errors <= 3:
                sc.log("  종목 %s 처리 중 오류: %s %s" % (code, type(e).__name__, str(e)[:120]))
        if n % 10 == 0:
            sc.log("진행", n, "/", len(cands))
    if lens:
        lens.sort()
        sc.log("종목별 받은 일수: 최소 %d / 중앙 %d / 최대 %d (평가에는 70일 이상 필요), 오류 %d건" % (lens[0], lens[len(lens) // 2], lens[-1], errors))
    if not all_recs:
        sc.log("평가할 데이터가 없습니다. 위의 '받은 일수'와 'API 응답 오류' 줄을 알려 주세요.")
        sys.exit(1)
    result, info = summarize(all_recs)
    text = render(result, info)
    print("\n===== 결과 시작 =====\n" + text + "\n===== 결과 끝 =====", flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fp:
            fp.write(text + "\n")
    os.makedirs("docs", exist_ok=True)
    with open("docs/backtest.json", "w", encoding="utf-8") as fp:
        json.dump({"info": info, "result": result}, fp, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()

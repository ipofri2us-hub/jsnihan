"""
0193T0 (SK하이닉스 레버리지) 변동률 7% 기반 시스템 트레이드
- 매 실행 시(오전 10시 트리거) 전일대비 변동률을 조회
- -7% 이하: 1유닛(TRADE_UNIT_AMOUNT, 기본 10만원) 매수 신호 (유닛 수 제한 없음)
- +7% 이상: 1유닛 매도 신호. 실제 보유량은 로컬에서 추적하지 않고 증권사 주문 결과로만 판단한다
  (보유가 없으면 주문이 거부되고 action=FAILED로 로그/텔레그램에 남는다)
- DRY_RUN=True 인 동안은 실제 주문을 넣지 않고 신호/로그/텔레그램 알림만 남긴다.
  최소 10거래일 로그를 검증한 뒤 DRY_RUN=False 로 바꿔서 실거래로 전환할 것.
- DRY_RUN=False 일 때는 신호가 뜨면 텔레그램으로 알리고, 텔레그램으로 "1"을 답장해야
  실제 주문이 나간다. (즉시 자동 주문 금지 - 사람 확인 게이트, cron 무인 실행 대응)
"""
import csv
import os
import time
from datetime import datetime

from hanCore import get_access_token, APP_KEY, APP_SECRET, ACCT_NO, ACCT_CODE, BASE_URL
import requests

from hanBalance import send_telegram, confirm_via_telegram

STOCK_CODE = os.getenv("TRADE_STOCK_CODE", "0193T0")
THRESHOLD_PCT = float(os.getenv("TRADE_THRESHOLD_PCT", "7.0"))
UNIT_AMOUNT = int(os.getenv("TRADE_UNIT_AMOUNT", "1000000"))

DRY_RUN      = os.getenv("TRADE_DRY_RUN", "1").strip() != "0"
CONFIRM_TRADE = os.getenv("TRADE_CONFIRM", "1").strip() != "0"  # 0=자동 실행
RUN_HOUR = int(os.getenv("TRADE_RUN_HOUR", "14"))

LOG_FILE = os.path.join(os.path.dirname(__file__), "log", "han", "trade_log_0193T0.csv")


def get_price_info(token: str, code: str) -> dict:
    url = f"{BASE_URL}/uapi/domestic-stock/v1/quotations/inquire-price"
    headers = {
        "Content-Type": "application/json",
        "authorization": f"Bearer {token}",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
        "tr_id": "FHKST01010100",
    }
    params = {
        "FID_COND_MRKT_DIV_CODE": "J",
        "FID_INPUT_ISCD": code,
    }
    resp = requests.get(url, headers=headers, params=params)
    resp.raise_for_status()
    data = resp.json()
    output = data.get("output", {})
    return {
        "price": int(output.get("stck_prpr", 0)),
        "prev_close": int(output.get("stck_sdpr", 0)),
        "change_rate": float(output.get("prdy_ctrt", 0)),
    }


def get_hashkey(body: dict) -> str:
    url = f"{BASE_URL}/uapi/hashkey"
    headers = {
        "Content-Type": "application/json",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
    }
    resp = requests.post(url, headers=headers, json=body)
    resp.raise_for_status()
    return resp.json()["HASH"]


def place_order(token: str, code: str, side: str, qty: int) -> dict:
    tr_id = "TTTC0802U" if side == "BUY" else "TTTC0801U"
    body = {
        "CANO": ACCT_NO,
        "ACNT_PRDT_CD": ACCT_CODE,
        "PDNO": code,
        "ORD_DVSN": "01",  # 시장가
        "ORD_QTY": str(qty),
        "ORD_UNPR": "0",
    }
    headers = {
        "Content-Type": "application/json",
        "authorization": f"Bearer {token}",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
        "tr_id": tr_id,
        "custtype": "P",
        "hashkey": get_hashkey(body),
    }
    url = f"{BASE_URL}/uapi/domestic-stock/v1/trading/order-cash"
    resp = requests.post(url, headers=headers, json=body)
    resp.raise_for_status()
    return resp.json()


def get_order_fill_price(token: str, odno: str) -> int:
    """주문체결조회로 실제 체결 평균가를 가져온다. 못 찾으면 0을 반환한다."""
    today = datetime.now().strftime("%Y%m%d")
    url = f"{BASE_URL}/uapi/domestic-stock/v1/trading/inquire-daily-ccld"
    headers = {
        "Content-Type": "application/json",
        "authorization": f"Bearer {token}",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
        "tr_id": "TTTC0081R",
        "custtype": "P",
    }
    params = {
        "CANO": ACCT_NO,
        "ACNT_PRDT_CD": ACCT_CODE,
        "INQR_STRT_DT": today,
        "INQR_END_DT": today,
        "SLL_BUY_DVSN_CD": "00",
        "INQR_DVSN": "00",
        "PDNO": "",
        "CCLD_DVSN": "00",
        "ORD_GNO_BRNO": "",
        "ODNO": odno,
        "INQR_DVSN_3": "00",
        "INQR_DVSN_1": "",
        "CTX_AREA_FK100": "",
        "CTX_AREA_NK100": "",
    }
    for _ in range(5):
        resp = requests.get(url, headers=headers, params=params)
        resp.raise_for_status()
        for row in resp.json().get("output1", []):
            if row.get("odno") == odno and int(row.get("tot_ccld_qty", 0)) > 0:
                return int(float(row.get("avg_prvs", 0)))
        time.sleep(1)
    return 0


LOG_FIELDS = [
    "datetime", "prev_close", "price", "fill_price", "change_rate",
    "signal", "action", "qty", "units_held_after", "reason", "dry_run", "fail_reason",
]


def get_buying_power(token: str, code: str, ord_unpr: int) -> int:
    """국내주식 매수가능조회 -> 미수 없는 매수가능수량."""
    url = f"{BASE_URL}/uapi/domestic-stock/v1/trading/inquire-psbl-order"
    headers = {
        "Content-Type": "application/json",
        "authorization": f"Bearer {token}",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
        "tr_id": "TTTC8908R",
        "custtype": "P",
    }
    params = {
        "CANO": ACCT_NO,
        "ACNT_PRDT_CD": ACCT_CODE,
        "PDNO": code,
        "ORD_UNPR": str(ord_unpr),
        "ORD_DVSN": "01",
        "CMA_EVLU_AMT_ICLD_YN": "N",
        "OVRS_ICLD_YN": "N",
    }
    resp = requests.get(url, headers=headers, params=params)
    resp.raise_for_status()
    output = resp.json().get("output", {})
    try:
        return int(output.get("nrcvb_buy_qty", 0))
    except ValueError:
        return 0


def log_trade(row: dict):
    is_new = not os.path.exists(LOG_FILE)
    full_row = {k: row.get(k, "") for k in LOG_FIELDS}
    with open(LOG_FILE, "a", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=LOG_FIELDS)
        if is_new:
            writer.writeheader()
        writer.writerow(full_row)


def main():
    now = datetime.now()
    print(f"[{now}] dryrun={DRY_RUN}")
    if now.weekday() >= 5:
        print(f"[{now}] 주말이라 건너뜀")
        return
    if now.hour != RUN_HOUR:
        print(f"[{now}] 지정된 실행 시각({RUN_HOUR}시)이 아니라 건너뜀")
        return

    token = get_access_token()
    info = get_price_info(token, STOCK_CODE)
    price = info["price"]
    prev_close = info["prev_close"]
    rate = info["change_rate"]

    signal = "HOLD"
    action = "NONE"
    qty = 0

    if rate <= -THRESHOLD_PCT:
        signal = "BUY"
        qty = max(1, UNIT_AMOUNT // price)
        reason = (
            f"전일종가 {prev_close:,}원 → 현재가 {price:,}원으로 {rate:+.2f}% "
            f"(기준 -{THRESHOLD_PCT}% 이하) 하락, 1유닛 추가 매수"
        )
    elif rate >= THRESHOLD_PCT:
        signal = "SELL"
        qty = max(1, UNIT_AMOUNT // price)
        reason = (
            f"전일종가 {prev_close:,}원 → 현재가 {price:,}원으로 {rate:+.2f}% "
            f"(기준 +{THRESHOLD_PCT}% 이상) 상승, 1유닛 매도 (보유 없으면 주문 거부됨)"
        )
    else:
        reason = (
            f"전일종가 {prev_close:,}원 → 현재가 {price:,}원, 변동률 {rate:+.2f}%로 "
            f"±{THRESHOLD_PCT}% 기준 미달이라 관망"
        )

    summary = (
        f"<b>📈 0193T0 시스템 트레이드 ({now.strftime('%Y-%m-%d %H:%M')})</b>\n"
        f"전일종가: {prev_close:,}원 / 현재가: {price:,}원 / 전일대비: {rate:+.2f}%\n"
        f"신호: {signal}\n"
        f"판단근거: {reason}"
    )

    fill_price = price  # DRY_RUN/취소/실패 시에는 현재가로 근사
    fail_reason = ""

    if signal in ("BUY", "SELL"):
        if DRY_RUN:
            action = "DRY_RUN"
            send_telegram(summary + f"\n[모의] {signal} {qty}주 (실주문 없음)")
        else:
            if CONFIRM_TRADE:
                proceed = confirm_via_telegram(summary + f"\n{signal} {qty}주 실주문 대기 중")
            else:
                send_telegram(summary + f"\n[자동 실행] {signal} {qty}주")
                proceed = True
            if proceed:
                if signal == "BUY":
                    max_qty = get_buying_power(token, STOCK_CODE, price)
                    if max_qty < 1:
                        action = "SKIPPED_NO_FUNDS"
                        fail_reason = "매수가능금액 부족 (매수가능수량 0)"
                        send_telegram(f"⚠️ BUY 건너뜀: 매수가능금액 부족 (요청 {qty}주 @ {price:,}원)")
                        qty = 0
                    elif max_qty < qty:
                        qty = max_qty
                        send_telegram(f"⚠️ 매수가능금액 부족으로 수량 축소: {qty}주만 매수 시도")
                if qty >= 1 and action != "SKIPPED_NO_FUNDS":
                    result = place_order(token, STOCK_CODE, signal, qty)
                    if result.get("rt_cd") == "0":
                        action = "EXECUTED"
                        odno = result.get("output", {}).get("ODNO") or result.get("output", {}).get("odno", "")
                        fill_price = get_order_fill_price(token, odno) or fill_price
                        send_telegram(f"✅ {signal} 주문 체결 요청 완료: {qty}주 @ {fill_price:,}원\n{result.get('msg1', '')}")
                    else:
                        action = "FAILED"
                        fail_reason = (result.get("msg1") or "").strip()
                        send_telegram(f"❌ {signal} 주문 실패: {fail_reason}")
            else:
                action = "CANCELLED"
                send_telegram("⏹ 사용자가 주문을 취소했습니다.")
    else:
        send_telegram(summary)

    log_trade({
        "datetime": now.strftime("%Y-%m-%d %H:%M:%S"),
        "prev_close": prev_close,
        "price": price,
        "fill_price": fill_price,
        "change_rate": rate,
        "signal": signal,
        "action": action,
        "qty": qty,
        "reason": reason,
        "dry_run": DRY_RUN,
        "fail_reason": fail_reason,
    })

    print(summary)
    print(f"action={action} qty={qty}")


if __name__ == "__main__":
    main()

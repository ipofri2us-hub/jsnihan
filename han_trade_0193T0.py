"""
0193T0 (SK하이닉스 레버리지) 변동률 7% 기반 시스템 트레이드
- 매 실행 시(오후 2시 트리거 가정) 전일대비 변동률을 조회
- -7% 이하: 1유닛(100만원) 매수 신호 (최대 5유닛까지만 보유)
- +7% 이상: 보유 유닛 중 1유닛 매도 신호 (보유한 만큼만 매도, 선매수 후매도)
- DRY_RUN=True 인 동안은 실제 주문을 넣지 않고 신호/로그/텔레그램 알림만 남긴다.
  최소 10거래일 로그를 검증한 뒤 DRY_RUN=False 로 바꿔서 실거래로 전환할 것.
- DRY_RUN=False 일 때는 신호가 뜨면 텔레그램으로 알리고, 콘솔에서 "1"을 입력해야
  실제 주문이 나간다. (즉시 자동 주문 금지 - 사람 확인 게이트)
"""
import csv
import json
import os
from datetime import datetime

from hantu_balance import get_access_token, APP_KEY, APP_SECRET, ACCT_NO, ACCT_CODE, BASE_URL
import requests

from han260620 import send_telegram

STOCK_CODE = os.getenv("TRADE_STOCK_CODE", "0193T0")
THRESHOLD_PCT = float(os.getenv("TRADE_THRESHOLD_PCT", "7.0"))
UNIT_AMOUNT = int(os.getenv("TRADE_UNIT_AMOUNT", "1000000"))
MAX_UNITS = int(os.getenv("TRADE_MAX_UNITS", "5"))

DRY_RUN = os.getenv("TRADE_DRY_RUN", "1").strip() != "0"
RUN_HOUR = int(os.getenv("TRADE_RUN_HOUR", "14"))

STATE_FILE = os.path.join(os.path.dirname(__file__), "positions_0193T0.json")
LOG_FILE = os.path.join(os.path.dirname(__file__), "trade_log_0193T0.csv")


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


def load_positions() -> list:
    if not os.path.exists(STATE_FILE):
        return []
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_positions(positions: list):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(positions, f, ensure_ascii=False, indent=2)


def log_trade(row: dict):
    is_new = not os.path.exists(LOG_FILE)
    with open(LOG_FILE, "a", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(row.keys()))
        if is_new:
            writer.writeheader()
        writer.writerow(row)


def confirm_in_console(message: str) -> bool:
    send_telegram(message + "\n\n진행하려면 콘솔에서 1을 입력하세요.")
    print(message)
    answer = input("진행하려면 1을 입력하세요 (그 외 입력 시 취소): ").strip()
    return answer == "1"


def main():
    now = datetime.now()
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

    positions = load_positions()
    units_held = len(positions)

    signal = "HOLD"
    action = "NONE"
    qty = 0

    if rate <= -THRESHOLD_PCT:
        if units_held < MAX_UNITS:
            signal = "BUY"
            qty = max(1, UNIT_AMOUNT // price)
            reason = (
                f"전일종가 {prev_close:,}원 → 현재가 {price:,}원으로 {rate:+.2f}% "
                f"(기준 -{THRESHOLD_PCT}% 이하) 하락, 보유 {units_held}/{MAX_UNITS}유닛이라 매수 가능"
            )
        else:
            signal = "SKIP_MAX_UNITS"
            reason = (
                f"전일종가 {prev_close:,}원 → 현재가 {price:,}원으로 {rate:+.2f}% 하락했으나 "
                f"이미 {units_held}/{MAX_UNITS}유닛 보유 중이라 매수 보류"
            )
    elif rate >= THRESHOLD_PCT:
        if units_held > 0:
            signal = "SELL"
            qty = positions[0]["qty"]
            reason = (
                f"전일종가 {prev_close:,}원 → 현재가 {price:,}원으로 {rate:+.2f}% "
                f"(기준 +{THRESHOLD_PCT}% 이상) 상승, 보유 {units_held}유닛 중 1유닛 매도"
            )
        else:
            signal = "SKIP_NO_HOLDINGS"
            reason = (
                f"전일종가 {prev_close:,}원 → 현재가 {price:,}원으로 {rate:+.2f}% 상승했으나 "
                f"보유 유닛이 없어 매도 불가"
            )
    else:
        reason = (
            f"전일종가 {prev_close:,}원 → 현재가 {price:,}원, 변동률 {rate:+.2f}%로 "
            f"±{THRESHOLD_PCT}% 기준 미달이라 관망"
        )

    summary = (
        f"<b>📈 0193T0 시스템 트레이드 ({now.strftime('%Y-%m-%d %H:%M')})</b>\n"
        f"전일종가: {prev_close:,}원 / 현재가: {price:,}원 / 전일대비: {rate:+.2f}%\n"
        f"보유 유닛: {units_held}/{MAX_UNITS}\n"
        f"신호: {signal}\n"
        f"판단근거: {reason}"
    )

    if signal in ("BUY", "SELL"):
        if DRY_RUN:
            action = "DRY_RUN"
            send_telegram(summary + f"\n[모의] {signal} {qty}주 (실주문 없음)")
            if signal == "BUY":
                positions.append({"date": now.strftime("%Y-%m-%d"), "price": price, "qty": qty})
            else:
                positions.pop(0)
            save_positions(positions)
        else:
            proceed = confirm_in_console(summary + f"\n{signal} {qty}주 실주문 대기 중")
            if proceed:
                result = place_order(token, STOCK_CODE, signal, qty)
                action = "EXECUTED"
                if signal == "BUY":
                    positions.append({"date": now.strftime("%Y-%m-%d"), "price": price, "qty": qty})
                else:
                    positions.pop(0)
                save_positions(positions)
                send_telegram(f"✅ {signal} 주문 체결 요청 완료: {qty}주\n{result.get('msg1', '')}")
            else:
                action = "CANCELLED"
                send_telegram("⏹ 사용자가 주문을 취소했습니다.")
    else:
        send_telegram(summary)

    log_trade({
        "datetime": now.strftime("%Y-%m-%d %H:%M:%S"),
        "prev_close": prev_close,
        "price": price,
        "change_rate": rate,
        "signal": signal,
        "action": action,
        "qty": qty,
        "units_held_after": len(positions),
        "reason": reason,
        "dry_run": DRY_RUN,
    })

    print(summary)
    print(f"action={action} qty={qty} units_held_after={len(positions)}")


if __name__ == "__main__":
    main()

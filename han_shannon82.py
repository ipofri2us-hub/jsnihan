"""
0193T0 (SK하이닉스 레버리지) / 214980 (현금 ETF) Shannon 8:2 + 직전거래가 ±10%/±20% 2단계 전략
- 평상시: 0193T0 80% / 214980 20% Shannon 밴드(±BAND_PCT%) 리밸런싱
- 직전 거래가 대비 DIP_PCT% 이상 하락 시: 214980 절반 매도 → 0193T0 절반 추가 매수 → dip_half 모드
  (기준가는 갱신하지 않고 유지 - 2단계 트리거 기준으로 계속 사용)
- dip_half 상태에서 (1단계와 동일한) 기준가 대비 DIP2_PCT% 이상 하락 시: 214980 잔여 전량 매도
  → 0193T0 추가 매수 → dip_buy(100%) 모드 전환, 기준가를 이때 체결가로 갱신
  (dip_half 상태에서 -DIP2_PCT%에 도달하지 못하면 별도 회복 조건 없이 계속 보유하며 감시만 함)
- dip_buy(100%) 상태에서 기준가 대비 RECOVERY_PCT% 이상 상승 시: 딥매수분 전량 매도 → 214980 재매수
  → 8:2 복귀, 기준가 갱신
  (기준가 = 마지막으로 이 전략이 매수 또는 매도한 가격 - 8:2 밴드 리밸런싱 체결로도 갱신됨)
- 보유 수량은 매 실행 시 잔고 API에서 실시간 조회 (state에 미저장)
- state: last_trade_price / mode(normal/dip_half/dip_buy) / dip_shares 만 저장
- DRY_RUN=True: 실주문 없이 신호/텔레그램만, state 변경 없음
- DRY_RUN=False: 텔레그램 "1" 확인 후 실주문, 체결 후 state 갱신
"""
import csv
import json
import os
from datetime import datetime
from dotenv import load_dotenv

ENV_PATH = os.getenv("ENV_PATH") or os.path.join(os.path.expanduser("~"), ".config", "jsnihan", ".env")
load_dotenv(ENV_PATH)

from hanCore import get_access_token, get_balance, format_balance
from han0193T0 import get_price_info, place_order, get_order_fill_price
from hanBalance import send_telegram, confirm_via_telegram

STOCK_CODE    = os.getenv("TRADE_STOCK_CODE", "0193T0")
CASH_CODE     = os.getenv("CASH_STOCK_CODE", "214980")
STOCK_RATIO   = float(os.getenv("SHANNON_STOCK_RATIO", "0.8"))
BAND_PCT      = float(os.getenv("SHANNON_BAND_PCT", "5.0"))
DIP_PCT       = float(os.getenv("SHANNON_DIP_PCT", "10.0"))
DIP2_PCT      = float(os.getenv("SHANNON_DIP2_PCT", "20.0"))
RECOVERY_PCT  = float(os.getenv("SHANNON_RECOVERY_PCT", "10.0"))
INIT_CAPITAL  = int(os.getenv("SHANNON_INIT_CAPITAL", "10000000"))
DRY_RUN        = os.getenv("REBAL_DRY_RUN", "1").strip() != "0"  # Shannon 전용 (딥바이/매도 + 리밸)
DIP_CONFIRM   = os.getenv("SHANNON_DIP_CONFIRM",   "1").strip() != "0"  # 등락 매수/매도 확인
REBAL_CONFIRM = os.getenv("SHANNON_REBAL_CONFIRM", "1").strip() != "0"  # Shannon 리밸 확인

STATE_FILE = os.path.join(os.path.dirname(__file__), "position", "han", "shannon82_state.json")
LOG_FILE   = os.path.join(os.path.dirname(__file__), "log", "han", "trade_log_shannon82.csv")

LOG_FIELDS = [
    "datetime", "mode", "stock_price", "prev_close", "cash_price",
    "signal", "action", "stock_qty", "cash_qty",
    "shares", "cash_shares", "dip_shares", "last_trade_price",
    "buy_trigger", "sell_trigger", "dry_run",
]


def load_state() -> dict | None:
    if not os.path.exists(STATE_FILE):
        return None
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_state(state: dict):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def log_trade(row: dict):
    is_new = not os.path.exists(LOG_FILE)
    full_row = {k: row.get(k, "") for k in LOG_FIELDS}
    with open(LOG_FILE, "a", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=LOG_FIELDS)
        if is_new:
            writer.writeheader()
        writer.writerow(full_row)


def compute_shannon_signal(shares: float, cash_shares: float,
                           stock_price: int, cash_price: int
                           ) -> tuple[str, int, int, float, float]:
    """
    returns: (signal, stock_qty, cash_qty, current_stock_ratio, total)
    BUY_STOCK  → 0193T0 매수 + 214980 매도
    SELL_STOCK → 0193T0 매도 + 214980 매수
    """
    stock_value = shares * stock_price
    cash_value  = cash_shares * cash_price
    total = stock_value + cash_value
    if total <= 0:
        return "HOLD", 0, 0, 0.0, 0.0

    current_ratio = stock_value / total
    if abs(current_ratio - STOCK_RATIO) * 100 < BAND_PCT:
        return "HOLD", 0, 0, current_ratio, total

    diff_value = total * STOCK_RATIO - stock_value
    stock_qty  = int(abs(diff_value) // stock_price)
    if stock_qty < 1:
        return "HOLD", 0, 0, current_ratio, total

    cash_qty = int(stock_qty * stock_price // cash_price)
    if diff_value > 0:
        return "BUY_STOCK", stock_qty, cash_qty, current_ratio, total
    else:
        return "SELL_STOCK", stock_qty, cash_qty, current_ratio, total


def gate(message: str, confirm: bool) -> bool:
    """confirm=True이면 텔레그램 "1" 대기, False이면 알림만 보내고 자동 진행."""
    if confirm:
        return confirm_via_telegram(message)
    send_telegram(message + "\n[자동 실행]")
    return True


def do_order(token, code: str, side: str, qty: int, est_price: int) -> tuple[int, str]:
    result = place_order(token, code, side, qty)
    if result.get("rt_cd") != "0":
        send_telegram(f"❌ {code} {side} 실패: {result.get('msg1', '')}")
        return est_price, "FAILED"
    odno = result.get("output", {}).get("ODNO") or result.get("output", {}).get("odno", "")
    fill = get_order_fill_price(token, odno) or est_price
    return fill, "EXECUTED"


def main():
    now = datetime.now()
    print(f"[{now}] DRY_RUN={DRY_RUN} (REBAL_DRY_RUN)")
    if now.weekday() >= 5:
        print(f"[{now}] 주말이라 건너뜀")
        return

    token       = get_access_token()
    stock_info  = get_price_info(token, STOCK_CODE)
    cash_info   = get_price_info(token, CASH_CODE)
    stock_price = stock_info["price"]
    prev_close  = stock_info["prev_close"]
    cash_price  = cash_info["price"]

    if stock_price <= 0 or cash_price <= 0:
        send_telegram(f"⚠️ 가격 조회 오류 (0193T0:{stock_price}, 214980:{cash_price}) - 장 마감 또는 API 오류")
        return

    # 실제 잔고에서 수량 조회
    balance     = get_balance(token)
    out_dir = os.path.join(os.path.dirname(__file__), "output", "han")
    os.makedirs(out_dir, exist_ok=True)
    fname = now.strftime("%Y%m%d_%H%M%S") + "_shannon.txt"
    with open(os.path.join(out_dir, fname), "w", encoding="utf-8") as f:
        f.write(format_balance(balance))

    holdings    = {h["pdno"]: int(h["hldg_qty"]) for h in balance.get("output1", [])}
    shares      = float(holdings.get(STOCK_CODE, 0))
    cash_shares = float(holdings.get(CASH_CODE, 0))
    total_value = shares * stock_price + cash_shares * cash_price

    state = load_state()

    # ── 최초 실행 ─────────────────────────────────────────────────────
    if state is None:
        stock_fill = stock_price

        if total_value > 0:
            # 잔고 있음 → last_trade_price = 현재가로 초기화, 이어서 리밸런싱
            state = {
                "init_date": now.strftime("%Y-%m-%d"),
                "mode": "normal",
                "dip_shares": 0.0,
                "last_trade_price": stock_price,
            }
            save_state(state)
            send_telegram(
                f"<b>🚀 Shannon 8:2 잔고 기반 초기화 ({now.strftime('%Y-%m-%d %H:%M')})</b>\n"
                f"0193T0: {shares:.0f}주 × {stock_price:,}원 = {shares*stock_price:,.0f}원\n"
                f"214980:  {cash_shares:.0f}주 × {cash_price:,}원 = {cash_shares*cash_price:,.0f}원\n"
                f"합산 총자산: {total_value:,.0f}원 | 주식비중: {shares*stock_price/total_value*100:.1f}%\n"
                f"직전거래가(초기): {stock_price:,}원"
            )
            log_trade({
                "datetime": now.strftime("%Y-%m-%d %H:%M:%S"), "mode": "init",
                "stock_price": stock_price, "prev_close": prev_close, "cash_price": cash_price,
                "signal": "INIT", "action": "BALANCE_INIT",
                "shares": shares, "cash_shares": cash_shares,
                "dip_shares": 0, "last_trade_price": stock_price,
                "buy_trigger": round(stock_price * (1 - DIP_PCT / 100)),
                "sell_trigger": round(stock_price * (1 + RECOVERY_PCT / 100)),
                "dry_run": DRY_RUN,
            })
            # fall through → 리밸런싱 신호 체크

        else:
            # 잔고 없음 → INIT_CAPITAL으로 신규 매수
            stock_budget   = int(INIT_CAPITAL * STOCK_RATIO)
            cash_budget    = INIT_CAPITAL - stock_budget
            init_stock_qty = int(stock_budget // stock_price)
            init_cash_qty  = int(cash_budget  // cash_price)

            summary = (
                f"<b>🚀 Shannon 8:2 신규 초기화 ({now.strftime('%Y-%m-%d %H:%M')})</b>\n"
                f"초기 자본: {INIT_CAPITAL:,}원 (두 종목 합산)\n"
                f"0193T0 {init_stock_qty}주 매수 @ {stock_price:,}원\n"
                f"214980  {init_cash_qty}주 매수 @ {cash_price:,}원"
            )
            action = "NONE"

            if DRY_RUN:
                action = "DRY_RUN_INIT"
                send_telegram(summary + "\n[모의] (실주문 없음)")
            else:
                proceed = gate(summary + "\n두 종목 동시 매수", DIP_CONFIRM)
                if not proceed:
                    send_telegram("⏹ 초기화 취소됨")
                    return
                stock_fill, a1 = do_order(token, STOCK_CODE, "BUY", init_stock_qty, stock_price)
                if a1 == "EXECUTED":
                    _, a2 = do_order(token, CASH_CODE, "BUY", init_cash_qty, cash_price)
                    action = "EXECUTED" if a2 == "EXECUTED" else "PARTIAL"
                    if action == "PARTIAL":
                        send_telegram(f"⚠️ 초기화 부분 실패 (0193T0:{a1} / 214980:{a2}) - 수동 확인 필요")
                    else:
                        send_telegram(f"✅ 초기화 완료\n0193T0 {init_stock_qty}주 / 214980 {init_cash_qty}주")
                else:
                    action = "FAILED"
                    send_telegram("⚠️ 초기화 실패: 0193T0 매수 불가")

            if action not in ("NONE", "DRY_RUN_INIT"):
                state = {
                    "init_date": now.strftime("%Y-%m-%d"),
                    "mode": "normal",
                    "dip_shares": 0.0,
                    "last_trade_price": stock_fill,
                }
                save_state(state)
            log_trade({
                "datetime": now.strftime("%Y-%m-%d %H:%M:%S"), "mode": "init",
                "stock_price": stock_price, "prev_close": prev_close, "cash_price": cash_price,
                "signal": "INIT", "action": action,
                "shares": shares, "cash_shares": cash_shares,
                "dip_shares": 0, "last_trade_price": stock_fill,
                "buy_trigger": round(stock_fill * (1 - DIP_PCT / 100)),
                "sell_trigger": round(stock_fill * (1 + RECOVERY_PCT / 100)),
                "dry_run": DRY_RUN,
            })
            return

    # ── 매일 실행 ─────────────────────────────────────────────────────
    mode             = state.get("mode", "normal")
    dip_shares       = state.get("dip_shares", 0.0)
    last_trade_price = state.get("last_trade_price", stock_price)

    buy_trigger  = last_trade_price * (1 - DIP_PCT / 100)
    sell_trigger = last_trade_price * (1 + RECOVERY_PCT / 100)

    stock_value   = shares * stock_price
    cash_value    = cash_shares * cash_price
    total         = stock_value + cash_value
    current_ratio = stock_value / total if total else 0

    signal, stock_qty, cash_qty = "HOLD", 0, 0
    action = "NONE"

    # ── 딥바이 모드: 직전 거래가 +RECOVERY_PCT% 매도 감시 ────────────
    if mode == "dip_buy":
        if last_trade_price <= 0:
            send_telegram("⚠️ last_trade_price=0 이상 상태 - state 파일 수동 확인 필요")
            return

        progress_pct = (stock_price / last_trade_price - 1) * 100
        summary = (
            f"<b>📊 Shannon 딥바이 모드 ({now.strftime('%Y-%m-%d %H:%M')})</b>\n"
            f"0193T0: {stock_price:,}원 | 직전거래가: {last_trade_price:,}원 ({progress_pct:+.1f}%)\n"
            f"214980: {cash_price:,}원\n"
            f"매도 목표: {sell_trigger:,.0f}원 (+{RECOVERY_PCT:.0f}%) | "
            f"딥매수분: {dip_shares:.0f}주 / 총보유: {shares:.0f}주"
        )

        if stock_price >= sell_trigger:
            signal    = "SELL_STOCK"
            stock_qty = int(dip_shares)
            if stock_qty < 1:
                send_telegram("⚠️ dip_shares=0 이상 상태 - state 파일 수동 확인 필요")
                return
            cash_qty  = int(stock_qty * stock_price // cash_price)
            summary  += f"\n🎯 매도 목표 달성! 딥매수분 {stock_qty}주 매도 + 214980 {cash_qty}주 매수 → 8:2 복귀"

            if DRY_RUN:
                action = "DRY_RUN"
                send_telegram(summary + "\n[모의] (실주문 없음)")
            else:
                proceed = gate(summary, DIP_CONFIRM)
                if proceed:
                    cur = get_price_info(token, STOCK_CODE)["price"]
                    if cur < sell_trigger:
                        msg = f"⛔ 딥매도 취소: 가격 반락 ({cur:,}원 < 목표 {sell_trigger:,.0f}원)"
                        send_telegram(msg)
                        action = "PRICE_CANCELLED"
                    else:
                        s_fill, a1 = do_order(token, STOCK_CODE, "SELL", stock_qty, cur)
                        if a1 == "EXECUTED":
                            cash_qty_buy = int(stock_qty * s_fill // cash_price)
                            c_fill, a2 = do_order(token, CASH_CODE, "BUY", cash_qty_buy, cash_price)
                            if a2 == "EXECUTED":
                                state.update({"mode": "normal", "dip_shares": 0.0, "last_trade_price": s_fill})
                                action = "EXECUTED"
                            else:
                                state.update({"mode": "normal", "dip_shares": 0.0, "last_trade_price": s_fill})
                                action = "PARTIAL"
                                send_telegram("⚠️ 214980 매수 실패 - 수동으로 214980 매수 필요")
                            save_state(state)
                            send_telegram(
                                f"{'✅' if action=='EXECUTED' else '⚠️'} 딥매수분 {stock_qty}주 SELL @ {s_fill:,}원\n"
                                f"214980 {cash_qty_buy}주 BUY: {a2}\n"
                                f"새 직전거래가: {s_fill:,}원"
                            )
                        else:
                            action = "FAILED"
                else:
                    action = "CANCELLED"
                    send_telegram("⏹ 주문 취소됨")
        else:
            send_telegram(summary)

    # ── 딥바이 절반 모드: 직전 거래가 -DIP2_PCT% 2차 전량매수 감시 (회복 조건 없음) ─
    elif mode == "dip_half":
        if last_trade_price <= 0:
            send_telegram("⚠️ last_trade_price=0 이상 상태 - state 파일 수동 확인 필요")
            return

        dip2_trigger = last_trade_price * (1 - DIP2_PCT / 100)
        progress_pct = (stock_price / last_trade_price - 1) * 100
        summary = (
            f"<b>📊 Shannon 딥바이 절반 모드 ({now.strftime('%Y-%m-%d %H:%M')})</b>\n"
            f"0193T0: {stock_price:,}원 | 기준가: {last_trade_price:,}원 ({progress_pct:+.1f}%)\n"
            f"2차 매수 기준: {dip2_trigger:,.0f}원 (-{DIP2_PCT:.0f}%) | 1차 딥매수분: {dip_shares:.0f}주"
        )

        if stock_price <= dip2_trigger and cash_shares >= 1:
            signal    = "BUY_STOCK"
            cash_qty  = int(cash_shares)
            stock_qty = int(cash_qty * cash_price // stock_price)
            summary  += f"\n🎯 2차 매수 기준 도달! 214980 {cash_qty}주 전량 매도 + 0193T0 {stock_qty}주 추가 매수 → 100% 딥바이 전환"

            if DRY_RUN:
                action = "DRY_RUN"
                send_telegram(summary + "\n[모의] (실주문 없음)")
            else:
                proceed = gate(summary, DIP_CONFIRM)
                if proceed:
                    c_fill, a1 = do_order(token, CASH_CODE, "SELL", cash_qty, cash_price)
                    if a1 == "FAILED":
                        action = "FAILED"
                    else:
                        cur_s = get_price_info(token, STOCK_CODE)["price"] or stock_price
                        stock_qty_buy = int(cash_qty * c_fill // cur_s)
                        s_fill, a2 = do_order(token, STOCK_CODE, "BUY", stock_qty_buy, cur_s)
                        if a2 == "EXECUTED":
                            state.update({
                                "mode": "dip_buy",
                                "dip_shares": dip_shares + float(stock_qty_buy),
                                "last_trade_price": s_fill,
                            })
                            action = "EXECUTED"
                            send_telegram(
                                f"✅ 2차 딥 BUY {stock_qty_buy}주 @ {s_fill:,}원\n"
                                f"214980 {cash_qty}주 매도 @ {c_fill:,}원\n"
                                f"100% 주식 모드 전환 | 매도 목표: {s_fill*(1+RECOVERY_PCT/100):,.0f}원\n"
                                f"새 기준가: {s_fill:,}원"
                            )
                        else:
                            action = "PARTIAL"
                            send_telegram("⚠️ 2차 딥BUY 실패: 214980 매도됐지만 0193T0 매수 실패 - 수동 매수 필요")
                        save_state(state)
                else:
                    action = "CANCELLED"
                    send_telegram("⏹ 주문 취소됨")
        else:
            send_telegram(summary)

    # ── 일반 모드: 직전 거래가 -DIP_PCT% 1차 절반매수 + 8:2 리밸런싱 ───
    else:
        if stock_price <= buy_trigger and cash_shares >= 1:
            signal    = "BUY_STOCK"
            half_cash_shares = int(cash_shares) // 2
            cash_qty  = half_cash_shares if half_cash_shares >= 1 else int(cash_shares)
            stock_qty = int(cash_qty * cash_price // stock_price)
            dip2_trigger = last_trade_price * (1 - DIP2_PCT / 100)
            summary = (
                f"<b>📉 Shannon 1차 딥매수 신호! ({now.strftime('%Y-%m-%d %H:%M')})</b>\n"
                f"직전거래가: {last_trade_price:,}원 → 현재가: {stock_price:,}원 "
                f"({(stock_price/last_trade_price-1)*100:+.1f}%, 기준 -{DIP_PCT:.0f}%)\n"
                f"214980 {cash_qty}주(보유 절반) 매도 + 0193T0 {stock_qty}주 추가 매수\n"
                f"2차 매수 기준: {dip2_trigger:,.0f}원 (-{DIP2_PCT:.0f}%, 기준가 유지)"
            )
            if DRY_RUN:
                action = "DRY_RUN"
                send_telegram(summary + "\n[모의] (실주문 없음)")
            else:
                proceed = gate(summary, DIP_CONFIRM)
                if proceed:
                    c_fill, a1 = do_order(token, CASH_CODE, "SELL", cash_qty, cash_price)
                    if a1 == "FAILED":
                        action = "FAILED"
                    else:
                        cur_s = get_price_info(token, STOCK_CODE)["price"] or stock_price
                        stock_qty_buy = int(cash_qty * c_fill // cur_s)
                        s_fill, a2 = do_order(token, STOCK_CODE, "BUY", stock_qty_buy, cur_s)
                        if a2 == "EXECUTED":
                            state.update({"mode": "dip_half", "dip_shares": float(stock_qty_buy)})
                            action = "EXECUTED"
                            send_telegram(
                                f"✅ 1차 딥 BUY {stock_qty_buy}주 @ {s_fill:,}원 (절반)\n"
                                f"214980 {cash_qty}주 매도 @ {c_fill:,}원\n"
                                f"기준가 유지: {last_trade_price:,}원 | 2차 매수 기준: {dip2_trigger:,.0f}원"
                            )
                        else:
                            action = "PARTIAL"
                            send_telegram("⚠️ 1차 딥BUY 실패: 214980 매도됐지만 0193T0 매수 실패 - 수동 매수 필요")
                        save_state(state)
                else:
                    action = "CANCELLED"
                    send_telegram("⏹ 주문 취소됨")

        else:
            # Shannon 8:2 밴드 리밸런싱
            signal, stock_qty, cash_qty, current_ratio, total = compute_shannon_signal(
                shares, cash_shares, stock_price, cash_price)

            summary = (
                f"<b>⚖️ Shannon 8:2 리밸런싱 ({now.strftime('%Y-%m-%d %H:%M')})</b>\n"
                f"0193T0: {stock_price:,}원 ({current_ratio*100:.1f}%) / 214980: {cash_price:,}원\n"
                f"총자산: {total:,.0f}원 | 직전거래가: {last_trade_price:,}원\n"
                f"매수기준: {buy_trigger:,.0f}원 / 매도기준: {sell_trigger:,.0f}원\n"
                f"신호: {signal}" + (
                    f"\n0193T0 {stock_qty}주 {'매수' if signal=='BUY_STOCK' else '매도'}"
                    f" + 214980 {cash_qty}주 {'매도' if signal=='BUY_STOCK' else '매수'}"
                    if signal != "HOLD" else ""
                )
            )

            if signal == "HOLD":
                send_telegram(summary)
            elif DRY_RUN:
                action = "DRY_RUN"
                send_telegram(summary + "\n[모의] (실주문 없음)")
            else:
                proceed = gate(summary, REBAL_CONFIRM)
                if proceed:
                    if signal == "BUY_STOCK":
                        c_fill, a1 = do_order(token, CASH_CODE, "SELL", cash_qty, cash_price)
                        if a1 == "EXECUTED":
                            cur_s = get_price_info(token, STOCK_CODE)["price"] or stock_price
                            stock_qty_rebal = int(cash_qty * c_fill // cur_s)
                            s_fill, a2 = do_order(token, STOCK_CODE, "BUY", stock_qty_rebal, cur_s)
                            action = "EXECUTED" if a2 == "EXECUTED" else "PARTIAL"
                            if a2 != "EXECUTED":
                                send_telegram("⚠️ 0193T0 매수 실패, 214980은 매도됨 - 수동 확인 필요")
                        else:
                            action = "FAILED"
                    else:  # SELL_STOCK
                        cur = get_price_info(token, STOCK_CODE)["price"]
                        fresh_signal, _, _, _, _ = compute_shannon_signal(shares, cash_shares, cur, cash_price)
                        if fresh_signal != "SELL_STOCK":
                            msg = f"⛔ 리밸 매도 취소: 가격 변동으로 비중 정상화 ({cur:,}원)"
                            send_telegram(msg)
                            action = "PRICE_CANCELLED"
                        else:
                            s_fill, a1 = do_order(token, STOCK_CODE, "SELL", stock_qty, cur)
                            if a1 == "EXECUTED":
                                cash_qty_rebal = int(stock_qty * s_fill // cash_price)
                                c_fill, a2 = do_order(token, CASH_CODE, "BUY", cash_qty_rebal, cash_price)
                                action = "EXECUTED" if a2 == "EXECUTED" else "PARTIAL"
                                if a2 != "EXECUTED":
                                    send_telegram("⚠️ 214980 매수 실패, 0193T0은 매도됨 - 수동 확인 필요")
                            else:
                                action = "FAILED"

                    if action == "EXECUTED":
                        state["last_trade_price"] = s_fill
                        save_state(state)
                        send_telegram(
                            f"✅ 리밸런싱 완료\n"
                            f"0193T0 {stock_qty}주 / 214980 {cash_qty}주\n"
                            f"새 직전거래가: {s_fill:,}원"
                        )
                else:
                    action = "CANCELLED"
                    send_telegram("⏹ 주문 취소됨")

    if action in ("EXECUTED", "PARTIAL"):
        balance     = get_balance(token)
        holdings    = {h["pdno"]: int(h["hldg_qty"]) for h in balance.get("output1", [])}
        shares      = float(holdings.get(STOCK_CODE, 0))
        cash_shares = float(holdings.get(CASH_CODE, 0))

    log_trade({
        "datetime": now.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": state.get("mode", mode),
        "stock_price": stock_price, "prev_close": prev_close, "cash_price": cash_price,
        "signal": signal, "action": action,
        "stock_qty": stock_qty, "cash_qty": cash_qty,
        "shares": shares, "cash_shares": cash_shares,
        "dip_shares": state.get("dip_shares", dip_shares),
        "last_trade_price": state.get("last_trade_price", last_trade_price),
        "buy_trigger": round(buy_trigger),
        "sell_trigger": round(sell_trigger),
        "dry_run": DRY_RUN,
    })
    print(f"mode={state.get('mode')} signal={signal} action={action} last_trade={state.get('last_trade_price'):,}")


if __name__ == "__main__":
    main()

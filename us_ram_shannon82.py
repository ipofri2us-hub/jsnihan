"""
RAM (Roundhill T-REX 2x Long DRAM Daily Target ETF) / SGOV (미국 단기국채 ETF) Shannon 8:2 + 직전거래가 ±10%/±20% 2단계 전략
- us_soxl_shannon82.py(SOXL/SGOV)와 동일한 구조를 RAM에 그대로 적용
- 평상시: RAM 80% / SGOV 20% Shannon 밴드(±BAND_PCT%) 리밸런싱
- 직전 거래가 대비 DIP_PCT% 이상 하락 시: SGOV 절반 매도 → RAM 절반 추가 매수 → dip_half 모드
  (기준가는 갱신하지 않고 유지 - 2단계 트리거 기준으로 계속 사용)
- dip_half 상태에서 (1단계와 동일한) 기준가 대비 DIP2_PCT% 이상 하락 시: SGOV 잔여 전량 매도
  → RAM 추가 매수 → dip_buy(100%) 모드 전환, 기준가를 이때 체결가로 갱신
  (dip_half 상태에서 -DIP2_PCT%에 도달하지 못하면 별도 회복 조건 없이 계속 보유하며 감시만 함)
- dip_buy(100%) 상태에서 기준가 대비 RECOVERY_PCT% 이상 상승 시: 추가분 전량 매도 → SGOV 재매수
  → 8:2 복귀, 기준가 갱신
  (기준가 = 마지막으로 이 전략이 매수 또는 매도한 가격 - 8:2 밴드 리밸런싱 체결로도 갱신됨)
- 보유 수량은 매 실행 시 해외잔고 API에서 실시간 조회 (state에 미저장)
- state: last_trade_price / mode(normal/dip_half/dip_buy) / dip_shares 만 저장
- DRY_RUN=True(기본값): 실주문 없이 신호/텔레그램만, state 변경 없음
  → SOXL 셰넌 전략과 동일하게, 최소 10거래일 로그를 검증한 뒤 US_RAM_REBAL_DRY_RUN=0으로 전환할 것
- 체결 평균단가(get_us_order_fill_price)는 KIS 응답 필드명을 라이브 주문으로 아직 검증하지 못했으므로,
  조회 실패 시 예상가(est_price)로 자동 폴백한다 (do_order 참고)
"""
import csv
import json
import os
from datetime import datetime

from hanCore import get_access_token
from us_Balance import get_us_balance
from hanBalance import send_telegram
from us_soxl_shannon82 import (
    get_us_price_info,
    do_order,
    gate,
    buy_with_retry,
)

STOCK_CODE    = os.getenv("US_RAM_STOCK_CODE", "RAM")
CASH_CODE     = os.getenv("US_RAM_CASH_CODE", "SGOV")
STOCK_RATIO   = float(os.getenv("US_RAM_SHANNON_STOCK_RATIO", "0.8"))
BAND_PCT      = float(os.getenv("US_RAM_SHANNON_BAND_PCT", "5.0"))
DIP_PCT       = float(os.getenv("US_RAM_SHANNON_DIP_PCT", "10.0"))
DIP2_PCT      = float(os.getenv("US_RAM_SHANNON_DIP2_PCT", "20.0"))
RECOVERY_PCT  = float(os.getenv("US_RAM_SHANNON_RECOVERY_PCT", "20.0"))
DRY_RUN       = os.getenv("US_RAM_REBAL_DRY_RUN", "1").strip() != "0"
DIP_CONFIRM   = os.getenv("US_RAM_SHANNON_DIP_CONFIRM", "1").strip() != "0"
REBAL_CONFIRM = os.getenv("US_RAM_SHANNON_REBAL_CONFIRM", "1").strip() != "0"

STATE_FILE = os.path.join(os.path.dirname(__file__), "position", "us", "us_ram_shannon82_state.json")
LOG_FILE   = os.path.join(os.path.dirname(__file__), "log", "us", "trade_log_us_ram_shannon82.csv")

LOG_FIELDS = [
    "datetime", "mode", "stock_price", "prev_close", "cash_price",
    "signal", "action", "stock_qty", "cash_qty",
    "shares", "cash_shares", "dip_shares", "last_trade_price",
    "buy_trigger", "sell_trigger", "dry_run", "fail_reason",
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
                           stock_price: float, cash_price: float
                           ) -> tuple[str, int, int, float, float]:
    """
    returns: (signal, stock_qty, cash_qty, current_stock_ratio, total)
    BUY_STOCK  → RAM 매수 + SGOV 매도
    SELL_STOCK → RAM 매도 + SGOV 매수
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


def main():
    now = datetime.now()
    print(f"[{now}] DRY_RUN={DRY_RUN} (US_RAM_REBAL_DRY_RUN)")
    if now.weekday() == 6:  # 일요일만 건너뜀 (토요일 04시 = 미국 금요일 장)
        print(f"[{now}] 일요일이라 건너뜀")
        return

    token       = get_access_token()
    stock_info  = get_us_price_info(token, STOCK_CODE)
    cash_info   = get_us_price_info(token, CASH_CODE)
    stock_price = stock_info["price"]
    prev_close  = stock_info["prev_close"]
    cash_price  = cash_info["price"]
    stock_excg  = stock_info["ovrs_excg_cd"]
    cash_excg   = cash_info["ovrs_excg_cd"]

    if stock_price <= 0 or cash_price <= 0:
        send_telegram(f"⚠️ 가격 조회 오류 (RAM:{stock_price}, SGOV:{cash_price}) - 장 마감 또는 API 오류")
        return

    # 실제 잔고에서 수량 조회
    balance = get_us_balance(token)
    out_dir = os.path.join(os.path.dirname(__file__), "output", "us")
    os.makedirs(out_dir, exist_ok=True)
    fname = now.strftime("%Y%m%d_%H%M%S") + "_ram_shannon.txt"
    from us_Balance import format_us_balance
    with open(os.path.join(out_dir, fname), "w", encoding="utf-8") as f:
        f.write(format_us_balance(balance))

    holdings    = {h["ovrs_pdno"]: float(h["ovrs_cblc_qty"]) for h in balance.get("output1", [])}
    shares      = holdings.get(STOCK_CODE, 0.0)
    cash_shares = holdings.get(CASH_CODE, 0.0)
    total_value = shares * stock_price + cash_shares * cash_price

    state = load_state()

    # ── 최초 실행 ─────────────────────────────────────────────────────
    if state is None:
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
                f"<b>🚀 US RAM Shannon 8:2 잔고 기반 초기화 ({now.strftime('%Y-%m-%d %H:%M')})</b>\n"
                f"RAM: {shares:.0f}주 × ${stock_price:,.2f} = ${shares*stock_price:,.2f}\n"
                f"SGOV: {cash_shares:.0f}주 × ${cash_price:,.2f} = ${cash_shares*cash_price:,.2f}\n"
                f"합산 총자산: ${total_value:,.2f} | 주식비중: {shares*stock_price/total_value*100:.1f}%\n"
                f"직전거래가(초기): ${stock_price:,.2f}"
            )
            log_trade({
                "datetime": now.strftime("%Y-%m-%d %H:%M:%S"), "mode": "init",
                "stock_price": stock_price, "prev_close": prev_close, "cash_price": cash_price,
                "signal": "INIT", "action": "BALANCE_INIT",
                "shares": shares, "cash_shares": cash_shares,
                "dip_shares": 0, "last_trade_price": stock_price,
                "buy_trigger": round(stock_price * (1 - DIP_PCT / 100), 2),
                "sell_trigger": round(stock_price * (1 + RECOVERY_PCT / 100), 2),
                "dry_run": DRY_RUN,
            })
            # fall through → 리밸런싱 신호 체크

        else:
            # 잔고 없음 → 자동 매수하지 않고 대기 (RAM/SGOV 초기 포지션은 수동으로 매수)
            send_telegram(
                f"<b>⏸ US RAM Shannon 대기 ({now.strftime('%Y-%m-%d %H:%M')})</b>\n"
                f"RAM/SGOV 보유 없음 - 초기 포지션을 수동 매수한 뒤 다시 실행하세요.\n"
                f"RAM: ${stock_price:,.2f} / SGOV: ${cash_price:,.2f}"
            )
            log_trade({
                "datetime": now.strftime("%Y-%m-%d %H:%M:%S"), "mode": "init",
                "stock_price": stock_price, "prev_close": prev_close, "cash_price": cash_price,
                "signal": "INIT", "action": "WAIT_MANUAL_BUY",
                "shares": shares, "cash_shares": cash_shares,
                "dip_shares": 0, "last_trade_price": stock_price,
                "buy_trigger": round(stock_price * (1 - DIP_PCT / 100), 2),
                "sell_trigger": round(stock_price * (1 + RECOVERY_PCT / 100), 2),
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
    fail_reason = ""

    # ── 딥바이 모드: 직전 거래가 +RECOVERY_PCT% 매도 감시 ────────────
    if mode == "dip_buy":
        if last_trade_price <= 0:
            send_telegram("⚠️ last_trade_price=0 이상 상태 - state 파일 수동 확인 필요")
            return

        progress_pct = (stock_price / last_trade_price - 1) * 100
        summary = (
            f"<b>📊 US RAM Shannon 딥바이 모드 ({now.strftime('%Y-%m-%d %H:%M')})</b>\n"
            f"RAM: ${stock_price:,.2f} | 직전거래가: ${last_trade_price:,.2f} ({progress_pct:+.1f}%)\n"
            f"SGOV: ${cash_price:,.2f}\n"
            f"매도 목표: ${sell_trigger:,.2f} (+{RECOVERY_PCT:.0f}%) | "
            f"딥매수분: {dip_shares:.0f}주 / 총보유: {shares:.0f}주"
        )

        if stock_price >= sell_trigger:
            signal    = "SELL_STOCK"
            stock_qty = int(dip_shares)
            if stock_qty < 1:
                send_telegram("⚠️ dip_shares=0 이상 상태 - state 파일 수동 확인 필요")
                return
            cash_qty  = int(stock_qty * stock_price // cash_price)
            summary  += f"\n🎯 매도 목표 달성! 딥매수분 {stock_qty}주 매도 + SGOV {cash_qty}주 매수 → 8:2 복귀"

            if DRY_RUN:
                action = "DRY_RUN"
                send_telegram(summary + "\n[모의] (실주문 없음)")
            else:
                proceed = gate(summary, DIP_CONFIRM)
                if proceed:
                    cur = get_us_price_info(token, STOCK_CODE)["price"]
                    if cur < sell_trigger:
                        msg = f"⛔ 딥매도 취소: 가격 반락 (${cur:,.2f} < 목표 ${sell_trigger:,.2f})"
                        send_telegram(msg)
                        action = "PRICE_CANCELLED"
                    else:
                        s_fill, a1, msg1 = do_order(token, stock_excg, STOCK_CODE, "SELL", stock_qty, cur)
                        if a1 == "EXECUTED":
                            cash_qty_buy = int(stock_qty * s_fill // cash_price)
                            c_fill, cash_qty_buy, a2, msg2 = buy_with_retry(
                                token, cash_excg, CASH_CODE, cash_qty_buy, cash_price)
                            if a2 == "EXECUTED":
                                state.update({"mode": "normal", "dip_shares": 0.0, "last_trade_price": s_fill})
                                action = "EXECUTED"
                            else:
                                state.update({"mode": "normal", "dip_shares": 0.0, "last_trade_price": s_fill})
                                action = "PARTIAL"
                                fail_reason = msg2
                                send_telegram(f"⚠️ SGOV 매수 실패 - 수동으로 SGOV 매수 필요\n사유: {msg2}")
                            save_state(state)
                            send_telegram(
                                f"{'✅' if action=='EXECUTED' else '⚠️'} 딥매수분 {stock_qty}주 SELL @ ${s_fill:,.2f}\n"
                                f"SGOV {cash_qty_buy}주 BUY: {a2}\n"
                                f"새 직전거래가: ${s_fill:,.2f}"
                            )
                        else:
                            action = "FAILED"
                            fail_reason = msg1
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
            f"<b>📊 US RAM Shannon 딥바이 절반 모드 ({now.strftime('%Y-%m-%d %H:%M')})</b>\n"
            f"RAM: ${stock_price:,.2f} | 기준가: ${last_trade_price:,.2f} ({progress_pct:+.1f}%)\n"
            f"2차 매수 기준: ${dip2_trigger:,.2f} (-{DIP2_PCT:.0f}%) | 1차 딥매수분: {dip_shares:.0f}주"
        )

        if stock_price <= dip2_trigger and cash_shares >= 1:
            signal    = "BUY_STOCK"
            cash_qty  = int(cash_shares)
            stock_qty = int(cash_qty * cash_price // stock_price)
            summary  += f"\n🎯 2차 매수 기준 도달! SGOV {cash_qty}주 전량 매도 + RAM {stock_qty}주 추가 매수 → 100% 딥바이 전환"

            if DRY_RUN:
                action = "DRY_RUN"
                send_telegram(summary + "\n[모의] (실주문 없음)")
            else:
                proceed = gate(summary, DIP_CONFIRM)
                if proceed:
                    c_fill, a1, msg1 = do_order(token, cash_excg, CASH_CODE, "SELL", cash_qty, cash_price)
                    if a1 == "FAILED":
                        action = "FAILED"
                        fail_reason = msg1
                    else:
                        cur_s = get_us_price_info(token, STOCK_CODE)["price"] or stock_price
                        stock_qty_buy = int(cash_qty * c_fill // cur_s)
                        s_fill, stock_qty_buy, a2, msg2 = buy_with_retry(
                            token, stock_excg, STOCK_CODE, stock_qty_buy, cur_s)
                        if a2 == "EXECUTED":
                            state.update({
                                "mode": "dip_buy",
                                "dip_shares": dip_shares + float(stock_qty_buy),
                                "last_trade_price": s_fill,
                            })
                            action = "EXECUTED"
                            send_telegram(
                                f"✅ 2차 딥 BUY {stock_qty_buy}주 @ ${s_fill:,.2f}\n"
                                f"SGOV {cash_qty}주 매도 @ ${c_fill:,.2f}\n"
                                f"100% 주식 모드 전환 | 매도 목표: ${s_fill*(1+RECOVERY_PCT/100):,.2f}\n"
                                f"새 기준가: ${s_fill:,.2f}"
                            )
                        else:
                            action = "PARTIAL"
                            fail_reason = msg2
                            send_telegram(f"⚠️ 2차 딥BUY 실패: SGOV 매도됐지만 RAM 매수 실패 - 수동 매수 필요\n사유: {msg2}")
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
                f"<b>📉 US RAM Shannon 1차 딥매수 신호! ({now.strftime('%Y-%m-%d %H:%M')})</b>\n"
                f"직전거래가: ${last_trade_price:,.2f} → 현재가: ${stock_price:,.2f} "
                f"({(stock_price/last_trade_price-1)*100:+.1f}%, 기준 -{DIP_PCT:.0f}%)\n"
                f"SGOV {cash_qty}주(보유 절반) 매도 + RAM {stock_qty}주 추가 매수\n"
                f"2차 매수 기준: ${dip2_trigger:,.2f} (-{DIP2_PCT:.0f}%, 기준가 유지)"
            )
            if DRY_RUN:
                action = "DRY_RUN"
                send_telegram(summary + "\n[모의] (실주문 없음)")
            else:
                proceed = gate(summary, DIP_CONFIRM)
                if proceed:
                    c_fill, a1, msg1 = do_order(token, cash_excg, CASH_CODE, "SELL", cash_qty, cash_price)
                    if a1 == "FAILED":
                        action = "FAILED"
                        fail_reason = msg1
                    else:
                        cur_s = get_us_price_info(token, STOCK_CODE)["price"] or stock_price
                        stock_qty_buy = int(cash_qty * c_fill // cur_s)
                        s_fill, stock_qty_buy, a2, msg2 = buy_with_retry(
                            token, stock_excg, STOCK_CODE, stock_qty_buy, cur_s)
                        if a2 == "EXECUTED":
                            state.update({"mode": "dip_half", "dip_shares": float(stock_qty_buy)})
                            action = "EXECUTED"
                            send_telegram(
                                f"✅ 1차 딥 BUY {stock_qty_buy}주 @ ${s_fill:,.2f} (절반)\n"
                                f"SGOV {cash_qty}주 매도 @ ${c_fill:,.2f}\n"
                                f"기준가 유지: ${last_trade_price:,.2f} | 2차 매수 기준: ${dip2_trigger:,.2f}"
                            )
                        else:
                            action = "PARTIAL"
                            fail_reason = msg2
                            send_telegram(f"⚠️ 1차 딥BUY 실패: SGOV 매도됐지만 RAM 매수 실패 - 수동 매수 필요\n사유: {msg2}")
                        save_state(state)
                else:
                    action = "CANCELLED"
                    send_telegram("⏹ 주문 취소됨")

        else:
            # Shannon 8:2 밴드 리밸런싱
            signal, stock_qty, cash_qty, current_ratio, total = compute_shannon_signal(
                shares, cash_shares, stock_price, cash_price)

            summary = (
                f"<b>⚖️ US RAM Shannon 8:2 리밸런싱 ({now.strftime('%Y-%m-%d %H:%M')})</b>\n"
                f"RAM: ${stock_price:,.2f} ({current_ratio*100:.1f}%) / SGOV: ${cash_price:,.2f}\n"
                f"총자산: ${total:,.2f} | 직전거래가: ${last_trade_price:,.2f}\n"
                f"매수기준: ${buy_trigger:,.2f} / 매도기준: ${sell_trigger:,.2f}\n"
                f"신호: {signal}" + (
                    f"\nRAM {stock_qty}주 {'매수' if signal=='BUY_STOCK' else '매도'}"
                    f" + SGOV {cash_qty}주 {'매도' if signal=='BUY_STOCK' else '매수'}"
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
                        c_fill, a1, msg1 = do_order(token, cash_excg, CASH_CODE, "SELL", cash_qty, cash_price)
                        if a1 == "EXECUTED":
                            cur_s = get_us_price_info(token, STOCK_CODE)["price"] or stock_price
                            stock_qty_rebal = int(cash_qty * c_fill // cur_s)
                            s_fill, stock_qty_rebal, a2, msg2 = buy_with_retry(
                                token, stock_excg, STOCK_CODE, stock_qty_rebal, cur_s)
                            action = "EXECUTED" if a2 == "EXECUTED" else "PARTIAL"
                            if a2 != "EXECUTED":
                                fail_reason = msg2
                                send_telegram(f"⚠️ RAM 매수 실패, SGOV은 매도됨 - 수동 확인 필요\n사유: {msg2}")
                        else:
                            action = "FAILED"
                            fail_reason = msg1
                    else:  # SELL_STOCK
                        cur = get_us_price_info(token, STOCK_CODE)["price"]
                        fresh_signal, _, _, _, _ = compute_shannon_signal(shares, cash_shares, cur, cash_price)
                        if fresh_signal != "SELL_STOCK":
                            msg = f"⛔ 리밸 매도 취소: 가격 변동으로 비중 정상화 (${cur:,.2f})"
                            send_telegram(msg)
                            action = "PRICE_CANCELLED"
                        else:
                            s_fill, a1, msg1 = do_order(token, stock_excg, STOCK_CODE, "SELL", stock_qty, cur)
                            if a1 == "EXECUTED":
                                cash_qty_rebal = int(stock_qty * s_fill // cash_price)
                                c_fill, cash_qty_rebal, a2, msg2 = buy_with_retry(
                                    token, cash_excg, CASH_CODE, cash_qty_rebal, cash_price)
                                action = "EXECUTED" if a2 == "EXECUTED" else "PARTIAL"
                                if a2 != "EXECUTED":
                                    fail_reason = msg2
                                    send_telegram(f"⚠️ SGOV 매수 실패, RAM은 매도됨 - 수동 확인 필요\n사유: {msg2}")
                            else:
                                action = "FAILED"
                                fail_reason = msg1

                    if action == "EXECUTED":
                        state["last_trade_price"] = s_fill
                        save_state(state)
                        send_telegram(
                            f"✅ 리밸런싱 완료\n"
                            f"RAM {stock_qty}주 / SGOV {cash_qty}주\n"
                            f"새 직전거래가: ${s_fill:,.2f}"
                        )
                else:
                    action = "CANCELLED"
                    send_telegram("⏹ 주문 취소됨")

    if action in ("EXECUTED", "PARTIAL"):
        balance     = get_us_balance(token)
        holdings    = {h["ovrs_pdno"]: float(h["ovrs_cblc_qty"]) for h in balance.get("output1", [])}
        shares      = holdings.get(STOCK_CODE, 0.0)
        cash_shares = holdings.get(CASH_CODE, 0.0)

    log_trade({
        "datetime": now.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": state.get("mode", mode),
        "stock_price": stock_price, "prev_close": prev_close, "cash_price": cash_price,
        "signal": signal, "action": action,
        "stock_qty": stock_qty, "cash_qty": cash_qty,
        "shares": shares, "cash_shares": cash_shares,
        "dip_shares": state.get("dip_shares", dip_shares),
        "last_trade_price": state.get("last_trade_price", last_trade_price),
        "buy_trigger": round(buy_trigger, 2),
        "sell_trigger": round(sell_trigger, 2),
        "dry_run": DRY_RUN,
        "fail_reason": fail_reason,
    })
    print(f"mode={state.get('mode')} signal={signal} action={action} last_trade={state.get('last_trade_price'):,.2f}")


if __name__ == "__main__":
    main()

"""
SK하이닉스 레버리지 ETF - Shannon's Demon 리밸런싱 백테스트
비교:
  1. Buy & Hold (50%)
  2. Buy & Hold (80%)
  3. Shannon 5:5 매일 리밸런싱
  4. Shannon 8:2 매일 리밸런싱
  5. Shannon 8:2 밴드(±5%)
  6. Shannon 8:2 밴드(±5%) + 딥바이(-10%/+20%)
초기 자본 2억
"""

DATA = [
    ("2026-05-27", 23765),
    ("2026-05-28", 24890),
    ("2026-05-29", 25730),
    ("2026-06-01", 26750),
    ("2026-06-02", 26190),
    ("2026-06-04", 24975),
    ("2026-06-05", 19950),
    ("2026-06-08", 16690),
    ("2026-06-09", 21935),
    ("2026-06-10", 18540),
    ("2026-06-11", 19490),
    ("2026-06-12", 20140),
    ("2026-06-15", 22780),
    ("2026-06-16", 24750),
    ("2026-06-17", 27565),
    ("2026-06-18", 31220),
    ("2026-06-19", 33000),
]

INIT_CAPITAL = 200_000_000


def run_buy_and_hold(stock_ratio: float = 0.5):
    price0 = DATA[0][1]
    shares = (INIT_CAPITAL * stock_ratio) / price0
    cash   = INIT_CAPITAL * (1 - stock_ratio)
    rows = []
    for date, price in DATA:
        stock_value = shares * price
        total = cash + stock_value
        rows.append((date, price, shares, cash, stock_value, total,
                     round(stock_value / total * 100, 1), "-"))
    return rows, 0


def run_shannon(stock_ratio: float = 0.5, band_pct: float = 0.0):
    price0 = DATA[0][1]
    shares = (INIT_CAPITAL * stock_ratio) / price0
    cash   = INIT_CAPITAL * (1 - stock_ratio)
    rebalance_count = 0
    rows = []
    for date, price in DATA:
        stock_value   = shares * price
        total         = cash + stock_value
        current_ratio = stock_value / total
        drift         = abs(current_ratio - stock_ratio) * 100

        if (band_pct == 0) or (drift >= band_pct):
            target_stock = total * stock_ratio
            cash    = total - target_stock
            shares  = target_stock / price
            stock_value = shares * price
            total   = cash + stock_value
            rebalance_count += 1

        rows.append((date, price, shares, cash, stock_value, total,
                     round(stock_value / total * 100, 1), "-"))
    return rows, rebalance_count


def run_shannon_dip(stock_ratio: float = 0.8, band_pct: float = 5.0,
                    dip_pct: float = 10.0, recovery_pct: float = 20.0):
    """
    Shannon 8:2 밴드 리밸런싱 + 딥바이 전략
    - ref_price 대비 dip_pct% 이상 하락 시: 현금 전량으로 추가 매수 → 100% 주식
    - 딥매수가 대비 recovery_pct% 상승 시: 딥매수분 전량 매도 → 8:2 복귀
    """
    price0 = DATA[0][1]
    shares = (INIT_CAPITAL * stock_ratio) / price0
    cash   = INIT_CAPITAL * (1 - stock_ratio)

    mode          = "normal"
    ref_price     = price0
    dip_shares    = 0.0
    dip_buy_price = 0

    rebalance_count = 0
    dip_count       = 0
    rows = []

    for date, price in DATA:
        event = "-"

        if mode == "dip_buy":
            recovery_target = dip_buy_price * (1 + recovery_pct / 100)
            if price >= recovery_target:
                # 딥매수분 매도 → 8:2 복귀
                cash        += dip_shares * price
                shares_after = shares
                dip_shares   = 0.0
                dip_buy_price = 0
                mode          = "normal"
                ref_price     = price
                event         = f"DIP_SELL@{price:,}"
                rebalance_count += 1
            # 딥바이 모드에서는 Shannon 리밸런싱 없음

        else:  # normal
            drop_trigger = ref_price * (1 - dip_pct / 100)

            if price <= drop_trigger and cash >= price:
                # 10% 하락 → 딥바이
                dip_qty       = int(cash // price)
                cash         -= dip_qty * price
                dip_shares    = float(dip_qty)
                dip_buy_price = price
                mode          = "dip_buy"
                event         = f"DIP_BUY@{price:,}"
                dip_count    += 1
            else:
                # Shannon 밴드 리밸런싱
                total         = shares * price + cash
                current_ratio = shares * price / total
                drift         = abs(current_ratio - stock_ratio) * 100
                if (band_pct == 0) or (drift >= band_pct):
                    target_stock  = total * stock_ratio
                    cash          = total - target_stock
                    shares        = target_stock / price
                    ref_price     = price
                    event         = f"REBAL@{price:,}"
                    rebalance_count += 1

        total_shares = shares + dip_shares
        stock_value  = total_shares * price
        total        = stock_value + cash
        ratio        = round(stock_value / total * 100, 1) if total else 0

        rows.append((date, price, total_shares, cash, stock_value, total, ratio, event))

    print(f"  딥바이 발동: {dip_count}회 / 리밸런싱+딥매도: {rebalance_count}회")
    return rows, rebalance_count + dip_count


def print_rows(title, rows, trade_count):
    print(f"\n=== {title} (거래 {trade_count}회) ===")
    header = f"{'날짜':<11} {'종가':>8} {'주식비중':>8} {'보유수량':>10} {'현금':>14} {'주식평가':>14} {'총자산':>14} {'이벤트'}"
    print(header)
    print("-" * len(header))
    for date, price, shares, cash, stock_value, total, ratio, event in rows:
        print(f"{date:<11} {price:>8,} {ratio:>7.1f}% {shares:>10,.1f} "
              f"{cash:>14,.0f} {stock_value:>14,.0f} {total:>14,.0f}  {event}")
    start_total = rows[0][5]
    end_total   = rows[-1][5]
    ret = (end_total / start_total - 1) * 100
    print("-" * len(header))
    print(f"최종 자산: {end_total:,.0f} 원  (수익률: {ret:+.2f}%)")


if __name__ == "__main__":
    scenarios = [
        ("Buy & Hold (주식 50%)",                lambda: run_buy_and_hold(0.5)),
        ("Buy & Hold (주식 80%)",                lambda: run_buy_and_hold(0.8)),
        ("Shannon 5:5 (매일 리밸런싱)",           lambda: run_shannon(0.5, 0.0)),
        ("Shannon 8:2 (매일 리밸런싱)",           lambda: run_shannon(0.8, 0.0)),
        ("Shannon 8:2 (밴드 ±5%)",               lambda: run_shannon(0.8, 5.0)),
        ("Shannon 8:2 (밴드±5% + 딥바이-10/+20)", lambda: run_shannon_dip(0.8, 5.0, 10.0, 20.0)),
    ]

    results = []
    for title, fn in scenarios:
        rows, cnt = fn()
        print_rows(title, rows, cnt)
        results.append((title, rows[-1][5], cnt))

    print("\n" + "=" * 70)
    print(f"{'전략':<40} {'최종 자산':>16} {'거래횟수':>6}")
    print("-" * 70)
    for title, final, cnt in results:
        print(f"{title:<40} {final:>16,.0f}원 {cnt:>5}회")

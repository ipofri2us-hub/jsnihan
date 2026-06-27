"""
SK하이닉스 레버리지 ETF - 새넌의 도깨비(Shannon's Demon) 리밸런싱 백테스트
초기: 현금 1억 + 주식 1억 (총 2억), 매일 종가 기준 50:50 리밸런싱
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

INIT_CASH = 100_000_000
INIT_STOCK_VALUE = 100_000_000


def run_shannon(rebalance_every_day=True):
    price0 = DATA[0][1]
    cash = INIT_CASH
    shares = INIT_STOCK_VALUE / price0

    rows = []
    for date, price in DATA:
        stock_value = shares * price
        total = cash + stock_value

        if rebalance_every_day:
            target = total / 2
            cash = target
            shares = target / price
            stock_value = shares * price
            total = cash + stock_value

        rows.append((date, price, shares, cash, stock_value, total))

    return rows


def run_buy_and_hold():
    price0 = DATA[0][1]
    shares = INIT_STOCK_VALUE / price0
    cash = INIT_CASH

    rows = []
    for date, price in DATA:
        stock_value = shares * price
        total = cash + stock_value
        rows.append((date, price, shares, cash, stock_value, total))
    return rows


def print_rows(title, rows):
    print(f"\n=== {title} ===")
    header = f"{'날짜':<11} {'종가':>8} {'보유수량':>12} {'현금':>15} {'주식평가':>15} {'총자산':>15}"
    print(header)
    print("-" * len(header))
    for date, price, shares, cash, stock_value, total in rows:
        print(f"{date:<11} {price:>8,} {shares:>12,.1f} {cash:>15,.0f} {stock_value:>15,.0f} {total:>15,.0f}")

    start_total = rows[0][5]
    end_total = rows[-1][5]
    ret = (end_total / start_total - 1) * 100
    print("-" * len(header))
    print(f"최종 자산: {end_total:,.0f} 원  (수익률: {ret:+.2f}%)")


if __name__ == "__main__":
    shannon_rows = run_shannon(rebalance_every_day=True)
    bh_rows = run_buy_and_hold()

    print_rows("새넌 도깨비 (매일 50:50 리밸런싱)", shannon_rows)
    print_rows("매수 후 보유 (Buy & Hold)", bh_rows)

    print(f"\n새넌 도깨비 최종: {shannon_rows[-1][5]:,.0f} 원")
    print(f"Buy & Hold 최종 : {bh_rows[-1][5]:,.0f} 원")
    print(f"차이            : {shannon_rows[-1][5] - bh_rows[-1][5]:+,.0f} 원")

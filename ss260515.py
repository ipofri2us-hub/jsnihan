import os
import yfinance as yf
import requests
import schedule
import time
from datetime import datetime
from dotenv import load_dotenv

ENV_PATH = os.getenv("ENV_PATH") or os.path.join(os.path.expanduser("~"), ".config", "jsnihan", ".env")
load_dotenv(ENV_PATH)

TOKEN = os.getenv("CHAT_TOKEN")
CHAT_ID = os.getenv("CHAT_ID")

def send_telegram(text):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    payload = {"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"}
    try:
        requests.post(url, data=payload)
    except Exception as e:
        print(f"[{datetime.now()}] 텔레그램 전송 에러: {e}")

def get_samsung_price():
    try:
        ticker = yf.Ticker("005930.KS")
        data = ticker.history(period="1d", interval="1m")
        if not data.empty:
            return int(data['Close'].iloc[-1])
    except Exception as e:
        print(f"[{datetime.now()}] 주가 조회 에러: {e}")
    return None

def job_hourly_routine():
    now = datetime.now()
    current_hour = now.hour
    
    print(f"[{now.strftime('%Y-%m-%d %H:%M:%S')}] 봇 정상 작동 중")
    if now.weekday() >= 5:
        print(f"[{now.strftime('%Y-%m-%d %H:%M:%S')}]")
        return 
    if 9 <= current_hour <= 17:
        price = get_samsung_price()
        if price:
            message = (
                f"<b>삼성전자(005930.KS)</b>\n"
                f" 시각: {now.strftime('%H:%M')}\n"
                f" 현재가: <b>{price:,}원</b>\n"
            )
            send_telegram(message)
            print(f"[{now.strftime('%H:%M:%S')}] 알림 전송 완료")

# 스케줄 등록: 매시 정각(:00)
schedule.every().hour.at(":00").do(job_hourly_routine)

# 봇 가동 시 최초 알림 (연결 테스트용)
send_telegram("🚀 <b>삼성전자 알림 에이전트 가동 시작!</b>\n잠시 후 9시부터 정각마다 주가를 브리핑합니다.")
print("에이전트 가동 시작. 매시 정각 대기 중...")

while True:
    schedule.run_pending()
    time.sleep(1)

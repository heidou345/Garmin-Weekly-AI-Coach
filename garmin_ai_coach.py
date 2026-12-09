import os
import json
import smtplib
import requests
from datetime import date, timedelta
from email.mime.text import MIMEText
from email.header import Header
from pathlib import Path
from garminconnect import Garmin
from google import genai

# ================= 基础配置 =================
GARMIN_EMAIL = os.getenv("GARMIN_EMAIL")
GARMIN_PASSWORD = os.getenv("GARMIN_PASSWORD")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

# 推送配置（微信 PushPlus 与 邮箱 SMTP，按需填写其一或全填）
PUSHPLUS_TOKEN = os.getenv("PUSHPLUS_TOKEN")    # 在 pushplus.plus 微信扫码获取

SMTP_HOST = os.getenv("SMTP_HOST", "smtp.qq.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "465"))
SMTP_USER = os.getenv("SMTP_USER")              # 发件邮箱
SMTP_PASS = os.getenv("SMTP_PASS")              # 邮箱授权码（非登录密码）
EMAIL_TO = os.getenv("EMAIL_TO", SMTP_USER)     # 收件邮箱，默认发给自己

IS_CN = True
DAYS_TO_FETCH = 7
TOKEN_DIR = Path("~/.garminconnect").expanduser()
OUTPUT_FILE = "garmin_summary.json"
# ============================================


def init_garmin() -> Garmin:
    if TOKEN_DIR.exists():
        try:
            client = Garmin(is_cn=IS_CN)
            client.login(str(TOKEN_DIR))
            return client
        except Exception:
            print("本地 Token 已失效，尝试重新登录...")

    if not GARMIN_EMAIL or not GARMIN_PASSWORD:
        raise ValueError("请先设置环境变量 GARMIN_EMAIL 和 GARMIN_PASSWORD")

    client = Garmin(GARMIN_EMAIL, GARMIN_PASSWORD, is_cn=IS_CN)
    client.login()
    client.garth.dump(str(TOKEN_DIR))
    return client


def fetch_garmin_data(client: Garmin, days: int = 7) -> dict:
    today = date.today()
    start_date = today - timedelta(days=days - 1)

    raw_activities = client.get_activities_by_date(
        start_date.isoformat(), today.isoformat()
    )
    activities = []
    for act in raw_activities:
        avg_speed = act.get("averageSpeed") or 0
        pace_str = (
            f"{int(1000 / avg_speed // 60)}'{int(1000 / avg_speed % 60):02d}\"/km"
            if avg_speed > 0 else "N/A"
        )
        activities.append({
            "date": act.get("startTimeLocal", "")[:10],
            "name": act.get("activityName"),
            "type": act.get("activityType", {}).get("typeKey"),
            "distance_km": round((act.get("distance") or 0) / 1000, 2),
            "duration_min": round((act.get("duration") or 0) / 60, 1),
            "avg_pace": pace_str,
            "avg_hr": act.get("averageHR"),
            "max_hr": act.get("maxHR"),
            "aerobic_te": act.get("aerobicTrainingEffect"),
            "anaerobic_te": act.get("anaerobicTrainingEffect"),
        })

    daily_health = []
    for i in range(days):
        d = (start_date + timedelta(days=i)).isoformat()
        try:
            stats = client.get_stats(d) or {}
            hrv = client.get_hrv_data(d) or {}
            sleep = client.get_sleep_data(d) or {}
            sleep_sec = (
                sleep.get("dailySleepDTO", {}).get("sleepTimeSeconds") or 0
            )
            daily_health.append({
                "date": d,
                "resting_hr": stats.get("restingHeartRate"),
                "avg_stress": stats.get("averageStressLevel"),
                "body_battery_high": stats.get("bodyBatteryHighestValue"),
                "body_battery_low": stats.get("bodyBatteryLowestValue"),
                "sleep_hours": round(sleep_sec / 3600, 2),
                "hrv_last_night_avg": hrv.get("hrvSummary", {}).get("lastNightAvg"),
                "hrv_status": hrv.get("hrvSummary", {}).get("status"),
            })
        except Exception as e:
            print(f"跳过 {d} 的部分健康数据: {e}")

    return {
        "period": f"{start_date.isoformat()} ~ {today.isoformat()}",
        "activities": activities,
        "daily_health": daily_health,
    }


def analyze_with_gemini(data: dict) -> str:
    if not GEMINI_API_KEY:
        raise ValueError("请先设置环境变量 GEMINI_API_KEY")

    client = genai.Client(api_key=GEMINI_API_KEY)
    prompt = f"""
你是一名专业的耐力跑与体能训练教练。以下是运动员最近 {DAYS_TO_FETCH} 天的佳明（Garmin）运动与恢复数据（JSON）：

{json.dumps(data, ensure_ascii=False, indent=2)}

请用 Markdown 格式输出一份简洁、可执行的中文周报，包含：
1. **本周训练负荷总结**：总跑量/运动时长、有氧与无氧刺激分布、配速与心率匹配度。
2. **身体恢复状态评估**：结合静息心率、HRV、睡眠和身体电量，判断是否存在疲劳累积。
3. **下周前 3 天训练与恢复建议**：给出具体的强度安排与注意事项。
"""
    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=prompt,
    )
    return response.text


def send_wechat(title: str, content: str):
    """通过 PushPlus 推送到微信（支持 Markdown 渲染）"""
    url = "http://www.pushplus.plus/send"
    payload = {
        "token": PUSHPLUS_TOKEN,
        "title": title,
        "content": content,
        "template": "markdown",
    }
    resp = requests.post(url, json=payload, timeout=15)
    result = resp.json()
    if result.get("code") == 200:
        print("微信推送成功")
    else:
        print(f"微信推送失败: {result}")


def send_email(subject: str, content: str):
    """通过 SMTP 推送到邮箱（QQ 邮箱 / 163 邮箱均适用）"""
    msg = MIMEText(content, "plain", "utf-8")
    msg["From"] = SMTP_USER
    msg["To"] = EMAIL_TO
    msg["Subject"] = Header(subject, "utf-8")

    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT) as server:
        server.login(SMTP_USER, SMTP_PASS)
        server.sendmail(SMTP_USER, [EMAIL_TO], msg.as_string())
    print("邮件推送成功")


if __name__ == "__main__":
    garmin_client = init_garmin()
    summary = fetch_garmin_data(garmin_client, days=DAYS_TO_FETCH)

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    report = analyze_with_gemini(summary)
    title = f"佳明周报 ({summary['period']})"

    if PUSHPLUS_TOKEN:
        send_wechat(title, report)
    if SMTP_USER and SMTP_PASS:
        send_email(title, report)
    if not PUSHPLUS_TOKEN and not SMTP_USER:
        print("未配置推送通道，报告内容如下：\n")
        print(report)

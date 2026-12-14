import os
import json
import smtplib
import requests
import markdown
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
EMAIL_TO = os.getenv("EMAIL_TO") or SMTP_USER    # 收件邮箱，默认发给自己

IS_CN = True
DAYS_TO_FETCH = 7
TOKEN_DIR = Path("~/.garminconnect").expanduser()
OUTPUT_FILE = "garmin_summary.json"
# ============================================


def init_garmin() -> Garmin:
    if not GARMIN_EMAIL or not GARMIN_PASSWORD:
        raise ValueError("请先设置环境变量 GARMIN_EMAIL 和 GARMIN_PASSWORD")

    client = Garmin(GARMIN_EMAIL, GARMIN_PASSWORD, is_cn=IS_CN)
    client.login(str(TOKEN_DIR))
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
你是一名专精“耐力跑 + 力量训练（并发训练）”的体能教练。

### 运动员画像与固定周课表（硬性约束）
- **基础数据**：身高 172cm、体重 57kg，具备半马 1:37 完赛能力。
- **每周固定时间规划（严禁建议更改训练日或把训练挪到无安排时段）**：
  - **周一**：上午 10:00 后跑步；晚上练背
  - **周二**：晚上练胸（无跑步）
  - **周三**：上午或下午长距离跑（无力量）
  - **周四**：晚上练背（无跑步）
  - **周五**：上午跑步；晚上练胸
  - **周六**：完全休息日
  - **周日**：上午速度训练；晚上腿部力量训练

### 最近 {DAYS_TO_FETCH} 天佳明数据（JSON）
{json.dumps(data, ensure_ascii=False, indent=2)}

请用 Markdown 输出一份结构清晰、直接可执行的中文周报，包含以下 4 个部分：
1. **本周核心数据看板**：用一张简洁的 Markdown 表格汇总总跑量、跑步次数、力量次数、平均静息心率、平均睡眠时长和 HRV 趋势。
2. **跑步与力量负荷评估**：分析有氧/无氧刺激分布、配速与心率匹配度；重点评估“周日上午速度跑 + 晚上练腿”后的下肢疲劳，以及周一、周五“上午跑 + 晚上上肢力量”的体能消耗。
3. **身体恢复状态评估**：结合静息心率、HRV、睡眠和身体电量，判断周六休息日后的恢复是否充分，是否存在疲劳累积。
4. **下周前 3 天执行建议（严格对应周一至周三）**：
   - **周一（10点后跑步 + 晚上练背）**：结合周日速度+练腿后的恢复情况，给出周一跑步的建议配速/跑量（如轻松恢复跑或有氧跑）及晚上练背的注意事项。
   - **周二（晚上练胸）**：给出力量强度或下肢主动恢复建议。
   - **周三（上午或下午长距离）**：给出具体距离、目标配速区间与补给提醒。
"""
    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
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
    """将 Markdown 报告渲染为带排版的 HTML 邮件并通过 SMTP 发送"""
    body_html = markdown.markdown(
        content,
        extensions=["tables", "fenced_code", "nl2br"],
    )

    html_template = f"""
    <!DOCTYPE html>
    <html>
    <head>
      <meta charset="utf-8">
      <style>
        body {{
          margin: 0; padding: 20px 12px;
          background-color: #f1f5f9;
          font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif;
          color: #1e293b; line-height: 1.7; font-size: 15px;
        }}
        .card {{
          max-width: 680px; margin: 0 auto;
          background: #ffffff; border-radius: 12px;
          overflow: hidden; box-shadow: 0 4px 16px rgba(15, 23, 42, 0.08);
        }}
        .header {{
          background: linear-gradient(135deg, #0f172a, #1d4ed8);
          color: #ffffff; padding: 24px 28px;
        }}
        .header h1 {{
          margin: 0; font-size: 20px; font-weight: 600; letter-spacing: 0.5px;
        }}
        .header p {{
          margin: 6px 0 0; font-size: 13px; color: #cbd5e1;
        }}
        .content {{
          padding: 24px 28px;
        }}
        .content h2, .content h3 {{
          color: #0f172a; border-left: 4px solid #2563eb;
          padding-left: 10px; margin-top: 24px; margin-bottom: 12px;
        }}
        .content table {{
          width: 100%; border-collapse: collapse; margin: 16px 0; font-size: 14px;
        }}
        .content th {{
          background-color: #f8fafc; color: #334155; font-weight: 600;
          text-align: left; padding: 10px 12px; border: 1px solid #e2e8f0;
        }}
        .content td {{
          padding: 10px 12px; border: 1px solid #e2e8f0;
        }}
        .content ul, .content ol {{
          padding-left: 20px; margin: 8px 0 16px;
        }}
        .content li {{
          margin-bottom: 6px;
        }}
        .content blockquote {{
          margin: 16px 0; padding: 12px 16px;
          background: #eff6ff; border-left: 4px solid #3b82f6;
          color: #1e3a8a; border-radius: 0 6px 6px 0;
        }}
        .footer {{
          text-align: center; padding: 14px 20px;
          background: #f8fafc; color: #94a3b8; font-size: 12px;
          border-top: 1px solid #e2e8f0;
        }}
      </style>
    </head>
    <body>
      <div class="card">
        <div class="header">
          <h1>🏃‍♂️ {subject}</h1>
          <p>Garmin Connect 数据自动同步 · Gemini AI 教练周度复盘</p>
        </div>
        <div class="content">
          {body_html}
        </div>
        <div class="footer">
          由 GitHub Actions 自动生成并发送 · 保持节奏，科学恢复
        </div>
      </div>
    </body>
    </html>
    """

    msg = MIMEText(html_template, "html", "utf-8")
    msg["From"] = SMTP_USER
    msg["To"] = EMAIL_TO
    msg["Subject"] = Header(subject, "utf-8")

    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT) as server:
        server.login(SMTP_USER, SMTP_PASS)
        server.sendmail(SMTP_USER, [EMAIL_TO], msg.as_string())
    print("HTML 邮件推送成功")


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

import os
import csv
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

PUSHPLUS_TOKEN = os.getenv("PUSHPLUS_TOKEN")
SMTP_HOST = os.getenv("SMTP_HOST", "smtp.qq.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "465"))
SMTP_USER = os.getenv("SMTP_USER")
SMTP_PASS = os.getenv("SMTP_PASS")
EMAIL_TO = os.getenv("EMAIL_TO") or SMTP_USER

IS_CN = True
TOKEN_DIR = Path("~/.garminconnect").expanduser()
DATA_DIR = Path("data")
ACTIVITIES_CSV = DATA_DIR / "activities_history.csv"
HEALTH_CSV = DATA_DIR / "daily_health_history.csv"

ACTIVITY_FIELDS = [
    "activity_id", "date", "name", "type", "distance_km", "duration_min",
    "avg_pace", "avg_hr", "max_hr", "avg_cadence", "calories",
    "training_load", "aerobic_te", "anaerobic_te",
]
HEALTH_FIELDS = [
    "date", "steps", "resting_hr", "avg_stress",
    "body_battery_high", "body_battery_low", "body_battery_charged", "body_battery_drained",
    "sleep_hours", "deep_sleep_min", "rem_sleep_min", "light_sleep_min", "awake_min",
    "sleep_score", "sleep_quality", "hrv_last_night_avg", "hrv_status",
    "training_readiness_score", "training_readiness_level", "recovery_time_hours",
]
# ============================================


def init_garmin() -> Garmin:
    if not GARMIN_EMAIL or not GARMIN_PASSWORD:
        raise ValueError("请先设置环境变量 GARMIN_EMAIL 和 GARMIN_PASSWORD")
    client = Garmin(GARMIN_EMAIL, GARMIN_PASSWORD, is_cn=IS_CN)
    client.login(str(TOKEN_DIR))
    return client


def _avg(values: list) -> float | None:
    valid = [v for v in values if v is not None]
    return round(sum(valid) / len(valid), 1) if valid else None


def _summarize_week(activities: list, daily_health: list) -> dict:
    run_acts = [a for a in activities if "run" in (a.get("type") or "").lower()]
    strength_acts = [a for a in activities if "strength" in (a.get("type") or "").lower()]
    return {
        "running_distance_km": round(sum(a.get("distance_km") or 0 for a in run_acts), 2),
        "running_count": len(run_acts),
        "strength_count": len(strength_acts),
        "total_training_load": round(sum(a.get("training_load") or 0 for a in activities), 1),
        "avg_sleep_hours": _avg([d.get("sleep_hours") for d in daily_health if (d.get("sleep_hours") or 0) > 0]),
        "avg_sleep_score": _avg([d.get("sleep_score") for d in daily_health]),
        "avg_deep_sleep_min": _avg([d.get("deep_sleep_min") for d in daily_health if (d.get("deep_sleep_min") or 0) > 0]),
        "avg_rem_sleep_min": _avg([d.get("rem_sleep_min") for d in daily_health if (d.get("rem_sleep_min") or 0) > 0]),
        "avg_resting_hr": _avg([d.get("resting_hr") for d in daily_health]),
        "avg_hrv": _avg([d.get("hrv_last_night_avg") for d in daily_health]),
    }


def save_to_csv(filepath: Path, rows: list[dict], key_field: str, fieldnames: list[str]):
    """按主键去重并按日期排序追加写入 CSV（utf-8-sig 适配 Excel）"""
    filepath.parent.mkdir(parents=True, exist_ok=True)
    existing = {}
    if filepath.exists():
        with open(filepath, "r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                if row.get(key_field):
                    existing[str(row[key_field])] = row

    for r in rows:
        k = r.get(key_field)
        if k is not None and str(k) != "":
            existing[str(k)] = {field: ("" if r.get(field) is None else r.get(field)) for field in fieldnames}

    sorted_rows = sorted(existing.values(), key=lambda x: (x.get("date", ""), str(x.get(key_field, ""))))
    with open(filepath, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(sorted_rows)
    print(f"已更新历史档案: {filepath}（共 {len(sorted_rows)} 条记录）")


def fetch_garmin_data(client: Garmin) -> dict:
    today = date.today()
    this_week_start = today - timedelta(days=6)
    last_week_start = today - timedelta(days=13)
    last_week_end = today - timedelta(days=7)

    # 1. 拉取最近 14 天运动记录
    raw_activities = client.get_activities_by_date(
        last_week_start.isoformat(), today.isoformat()
    )
    this_week_acts, last_week_acts = [], []
    this_week_start_str = this_week_start.isoformat()

    for act in raw_activities:
        avg_speed = act.get("averageSpeed") or 0
        pace_str = (
            f"{int(1000 / avg_speed // 60)}'{int(1000 / avg_speed % 60):02d}\"/km"
            if avg_speed > 0 else "N/A"
        )
        act_date = act.get("startTimeLocal", "")[:10]
        record = {
            "activity_id": act.get("activityId"),
            "date": act_date,
            "name": act.get("activityName"),
            "type": act.get("activityType", {}).get("typeKey"),
            "distance_km": round((act.get("distance") or 0) / 1000, 2),
            "duration_min": round((act.get("duration") or 0) / 60, 1),
            "avg_pace": pace_str,
            "avg_hr": act.get("averageHR"),
            "max_hr": act.get("maxHR"),
            "avg_cadence": act.get("averageRunningCadenceInStepsPerMinute"),
            "calories": act.get("calories"),
            "training_load": act.get("activityTrainingLoad"),
            "aerobic_te": act.get("aerobicTrainingEffect"),
            "anaerobic_te": act.get("anaerobicTrainingEffect"),
        }
        if act_date >= this_week_start_str:
            this_week_acts.append(record)
        else:
            last_week_acts.append(record)

    # 2. 拉取最近 14 天健康与睡眠结构
    this_week_health, last_week_health = [], []
    for i in range(14):
        current_date = last_week_start + timedelta(days=i)
        d = current_date.isoformat()
        day_record = {"date": d}

        try:
            stats = client.get_stats(d) or {}
            day_record.update({
                "steps": stats.get("totalSteps"),
                "resting_hr": stats.get("restingHeartRate"),
                "avg_stress": stats.get("averageStressLevel"),
                "body_battery_high": stats.get("bodyBatteryHighestValue"),
                "body_battery_low": stats.get("bodyBatteryLowestValue"),
                "body_battery_charged": stats.get("bodyBatteryChargedValue"),
                "body_battery_drained": stats.get("bodyBatteryDrainedValue"),
            })
        except Exception as e:
            print(f"跳过 {d} 基础健康数据: {e}")

        try:
            sleep = client.get_sleep_data(d) or {}
            dto = sleep.get("dailySleepDTO") or {}
            overall_score = (dto.get("sleepScores") or {}).get("overall") or {}
            day_record.update({
                "sleep_hours": round((dto.get("sleepTimeSeconds") or 0) / 3600, 2),
                "deep_sleep_min": round((dto.get("deepSleepSeconds") or 0) / 60),
                "rem_sleep_min": round((dto.get("remSleepSeconds") or 0) / 60),
                "light_sleep_min": round((dto.get("lightSleepSeconds") or 0) / 60),
                "awake_min": round((dto.get("awakeSleepSeconds") or 0) / 60),
                "sleep_score": overall_score.get("value"),
                "sleep_quality": overall_score.get("qualifierKey"),
            })
        except Exception as e:
            print(f"跳过 {d} 睡眠数据: {e}")

        try:
            hrv = client.get_hrv_data(d) or {}
            hrv_summary = hrv.get("hrvSummary") or {}
            day_record.update({
                "hrv_last_night_avg": hrv_summary.get("lastNightAvg"),
                "hrv_status": hrv_summary.get("status"),
            })
        except Exception as e:
            print(f"跳过 {d} HRV 数据: {e}")

        try:
            readiness = client.get_training_readiness(d)
            if isinstance(readiness, list) and readiness:
                morning = next(
                    (r for r in readiness if r.get("inputContext") == "AFTER_WAKEUP_RESET"),
                    readiness[0],
                )
                day_record.update({
                    "training_readiness_score": morning.get("score"),
                    "training_readiness_level": morning.get("level"),
                    "recovery_time_hours": round((morning.get("recoveryTime") or 0) / 60, 1),
                })
        except Exception as e:
            print(f"跳过 {d} 训练准备度: {e}")

        if current_date >= this_week_start:
            this_week_health.append(day_record)
        else:
            last_week_health.append(day_record)

    # 3. 当前训练状态与 VO2 Max
    training_status = {}
    try:
        ts = client.get_training_status(today.isoformat()) or {}
        vo2 = ((ts.get("mostRecentVO2Max") or {}).get("generic") or {})
        latest_map = ((ts.get("mostRecentTrainingStatus") or {}).get("latestTrainingStatusData") or {})
        latest_ts = next(iter(latest_map.values()), {}) if isinstance(latest_map, dict) else {}
        acute_dto = latest_ts.get("acuteTrainingLoadDTO") or {}
        training_status = {
            "vo2_max": vo2.get("vo2MaxPreciseValue") or vo2.get("vo2MaxValue"),
            "status_phrase": latest_ts.get("trainingStatusFeedbackPhrase"),
            "acute_load": acute_dto.get("dailyTrainingLoadAcute"),
            "chronic_load": acute_dto.get("dailyTrainingLoadChronic"),
            "acwr_ratio": acute_dto.get("dailyAcuteChronicWorkloadRatio"),
            "acwr_status": acute_dto.get("acwrStatus"),
        }
    except Exception as e:
        print(f"跳过训练状态数据: {e}")

    # 4. 追加归档到历史 CSV
    save_to_csv(ACTIVITIES_CSV, last_week_acts + this_week_acts, "activity_id", ACTIVITY_FIELDS)
    save_to_csv(HEALTH_CSV, last_week_health + this_week_health, "date", HEALTH_FIELDS)

    return {
        "period": f"{this_week_start.isoformat()} ~ {today.isoformat()}",
        "last_week_period": f"{last_week_start.isoformat()} ~ {last_week_end.isoformat()}",
        "training_status": training_status,
        "weekly_comparison": {
            "last_week": _summarize_week(last_week_acts, last_week_health),
            "this_week": _summarize_week(this_week_acts, this_week_health),
        },
        "this_week_detail": {
            "activities": this_week_acts,
            "daily_health": this_week_health,
        },
        "last_week_detail": {
            "activities": last_week_acts,
            "daily_health": last_week_health,
        },
    }


def analyze_with_gemini(data: dict) -> str:
    if not GEMINI_API_KEY:
        raise ValueError("请先设置环境变量 GEMINI_API_KEY")

    client = genai.Client(api_key=GEMINI_API_KEY)
    prompt = f"""
你是一名专精“耐力跑 + 力量训练（并发训练）”的体能与恢复教练。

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

### 最近 14 天佳明数据（已拆分为上周与本周，JSON）
{json.dumps(data, ensure_ascii=False, indent=2)}

请用 Markdown 输出一份结构清晰、直接可执行的中文周报，包含以下 4 个部分：
1. **本周 vs 上周环比数据看板**：直接使用 `weekly_comparison` 中的汇总数值，输出一张 4 列 Markdown 表格（`指标 | 上周 | 本周 | 环比变化`），必须包含：总跑量（km）、跑步/力量次数、周总训练负荷、平均睡眠时长与睡眠分数、平均深睡/REM 时长、平均静息心率、平均 HRV；表格下方用 1 行补充当前 VO2 Max 与急慢性负荷比（ACWR）。
2. **双周负荷趋势与训练评估**：结合两周的跑量增减幅度（检查是否超过 10%-15% 的安全增幅）、配速心率匹配度、步频与 ACWR 状态，评估训练刺激是否合理；重点分析本周“周日上午速度跑 + 晚上练腿”带来的下肢压力。
3. **睡眠与身体恢复趋势诊断**：对比两周的**睡眠分数、深睡/REM 时长、静息心率和 HRV 走势**（如静息心率抬升或 HRV 持续走低则明确给出疲劳预警），指出本周恢复最差的 1-2 天及原因，并给出具体改善动作。
4. **本周前 3 天执行建议（严格对应周一至周三）**：
   - **周一（10点后跑步 + 晚上练背）**：结合双周疲劳趋势与昨夜睡眠/HRV/训练准备度，给出今日跑步配速、跑量及晚上练背的强度建议。
   - **周二（晚上练胸）**：给出力量强度控制与下肢主动恢复建议。
   - **周三（上午或下午长距离）**：结合两周跑量走势，给出具体距离、目标配速区间与补给提醒。
"""
    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
    )
    return response.text


def send_wechat(title: str, content: str):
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
          margin: 0; padding: 20px 12px; background-color: #f1f5f9;
          font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif;
          color: #1e293b; line-height: 1.7; font-size: 15px;
        }}
        .card {{
          max-width: 680px; margin: 0 auto; background: #ffffff;
          border-radius: 12px; overflow: hidden; box-shadow: 0 4px 16px rgba(15, 23, 42, 0.08);
        }}
        .header {{
          background: linear-gradient(135deg, #0f172a, #1d4ed8);
          color: #ffffff; padding: 24px 28px;
        }}
        .header h1 {{ margin: 0; font-size: 20px; font-weight: 600; }}
        .header p {{ margin: 6px 0 0; font-size: 13px; color: #cbd5e1; }}
        .content {{ padding: 24px 28px; }}
        .content h2, .content h3 {{
          color: #0f172a; border-left: 4px solid #2563eb;
          padding-left: 10px; margin-top: 24px; margin-bottom: 12px;
        }}
        .content table {{ width: 100%; border-collapse: collapse; margin: 16px 0; font-size: 14px; }}
        .content th {{
          background-color: #f8fafc; color: #334155; font-weight: 600;
          text-align: left; padding: 10px 12px; border: 1px solid #e2e8f0;
        }}
        .content td {{ padding: 10px 12px; border: 1px solid #e2e8f0; }}
        .content ul, .content ol {{ padding-left: 20px; margin: 8px 0 16px; }}
        .content li {{ margin-bottom: 6px; }}
        .content blockquote {{
          margin: 16px 0; padding: 12px 16px; background: #eff6ff;
          border-left: 4px solid #3b82f6; color: #1e3a8a; border-radius: 0 6px 6px 0;
        }}
        .footer {{
          text-align: center; padding: 14px 20px; background: #f8fafc;
          color: #94a3b8; font-size: 12px; border-top: 1px solid #e2e8f0;
        }}
      </style>
    </head>
    <body>
      <div class="card">
        <div class="header">
          <h1>🏃‍♂️ {subject}</h1>
          <p>Garmin Connect 双周趋势自动同步 · Gemini AI 教练周度复盘</p>
        </div>
        <div class="content">{body_html}</div>
        <div class="footer">由 GitHub Actions 自动生成并归档 · 保持节奏，科学恢复</div>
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
    summary = fetch_garmin_data(garmin_client)
    report = analyze_with_gemini(summary)
    title = f"佳明周报 ({summary['period']})"

    if PUSHPLUS_TOKEN:
        send_wechat(title, report)
    if SMTP_USER and SMTP_PASS:
        send_email(title, report)

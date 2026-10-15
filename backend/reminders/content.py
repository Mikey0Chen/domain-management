"""Plain-text notification content: counts and a login link by default, names only when enabled."""

from datetime import timedelta

from django.utils import timezone

MAX_LISTED = 50
SECTION_TITLES = {
    "level": "新触发的到期提醒",
    "escalated": "升级提醒：超过约定工作日仍未确认",
    "digest": "到期前每日汇总",
}


def remaining_text(expires_on, today):
    if expires_on is None:
        return "到期时间未知"
    days = (expires_on - today).days
    if days < 0:
        return f"已过期 {-days} 天"
    if days == 0:
        return "今天到期"
    return f"剩余 {days} 天"


def asset_line(asset, today, now):
    flags = []
    if asset.missing_since:
        flags.append("本次同步未见，待核查")
    if asset.last_seen_at < now - timedelta(hours=24):
        flags.append("云侧信息超过 24 小时未刷新")
    suffix = f"（{'；'.join(flags)}）" if flags else ""
    return f"- {asset.name} {remaining_text(asset.expires_on, today)}{suffix}"


def footer(rule):
    link = rule.login_url or "（登录地址请向域名管理员获取）"
    return (
        f"登录域名管理台处理待办：{link}\n"
        "说明：邮件发送成功不代表事项已处理，请在系统内确认或发起续费流程。"
        "本邮件由系统自动发送，请勿回复。"
    )


def render(kind, events, rule, now):
    today = timezone.localtime(now).date()
    sections = []
    seen = {}
    for key in ("level", "escalated", "digest"):
        reminders = {}
        for event in events:
            if event.kind == key:
                reminders.setdefault(event.reminder_id, event.reminder)
        if not reminders:
            continue
        for reminder in reminders.values():
            seen.setdefault(reminder.asset_id, reminder.asset)
        lines = [f"{SECTION_TITLES[key]}（{len(reminders)}）"]
        if key == "digest":
            acknowledged = sum(1 for item in reminders.values() if item.status == "acknowledged")
            if acknowledged:
                lines.append(f"其中 {acknowledged} 个已确认知悉但尚未完成处理。")
        if rule.include_domain_names:
            listed = list(reminders.values())[:MAX_LISTED]
            lines.extend(asset_line(item.asset, today, now) for item in listed)
            if len(reminders) > MAX_LISTED:
                lines.append(f"…等共 {len(reminders)} 个，请登录查看完整列表。")
        else:
            lines.append("请登录系统查看域名明细。")
        sections.append("\n".join(lines))
    total = len(seen)
    stale = sum(1 for asset in seen.values() if asset.last_seen_at < now - timedelta(hours=24))
    missing = sum(1 for asset in seen.values() if asset.missing_since)
    if kind == "owner":
        subject = f"【域名管理】你有 {total} 个域名需要处理"
        heading = f"你负责的 {total} 个域名需要处理（{today}）。"
    else:
        subject = f"【域名管理】{total} 个域名事项需要管理员处理"
        heading = f"{total} 个域名事项需要域名管理员处理（{today}）。"
    notes = []
    if stale:
        notes.append(f"{stale} 个域名的云侧信息超过 24 小时未刷新")
    if missing:
        notes.append(f"{missing} 个域名在最近一次同步中未见，请先核实")
    body = heading + "\n\n" + "\n\n".join(sections)
    if notes:
        body += "\n\n数据提示：" + "；".join(notes) + "。"
    return subject, body + "\n\n" + footer(rule)


def render_test(rule):
    return (
        "这是一封通知渠道测试邮件。\n\n"
        "收到本邮件说明 SMTP 配置可用；实际到期提醒将按通知规则发送。\n\n" + footer(rule)
    )

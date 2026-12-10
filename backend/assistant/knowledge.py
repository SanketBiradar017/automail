"""What each AutoMail screen does, written from the app's real features. The Copilot answers "what can I do here?" and
"how does X work?" from this, so it never has to guess. Keep it in step with the UI."""

SCREEN_HELP = {
    "home": "Home: overview of everything AutoMail does, with shortcuts to every feature.",
    "assistant": "AI Copilot: talk or type to operate the app. It can open screens, find who hasn't replied, prepare and schedule follow-ups, and answer questions. It asks before sending, scheduling or cancelling.",
    "compose": "Compose: describe an email and AI writes it, edit it, attach files, optionally add automatic follow-ups, then send from your Gmail.",
    "bulk": "Bulk Campaigns: Standard mode pastes or uploads a CSV (up to 500 recipients) and sends your email to everyone in it. Smart Send AI mode (100 recipients max) writes a different email for each person from your file and goal, lets you review, edit, approve or exclude each one, then send or schedule. Nothing is sent without approval.",
    "history": "Email History: every campaign you sent, with per-email status (sent, failed), replies and bounces. You can open a campaign and delete emails or campaigns.",
    "schedule": "Schedule: send an email later in any time zone, optionally repeating (daily, weekly and so on). You can edit, duplicate, cancel or retry scheduled emails, and add follow-ups.",
    "followups": "Follow-ups: automatic reminders in the same Gmail thread. Each sequence waits N hours, sends up to a maximum number of follow-ups with a gap between them, and stops the moment the person replies. You can pause, resume, cancel, edit or retry a sequence.",
    "templates": "Templates: built-in and your own email templates. Search, favourite, duplicate, edit, or generate a new one with AI, then use it to write an email.",
    "inbox": "Inbox: your Gmail inbox inside AutoMail (needs Gmail read access).",
    "inboxanalysis": "Inbox Analysis: AI reads your inbox and sorts it into Important, Needs reply, Meetings, Action needed, Low priority and Urgent (Critical/High/Medium/Low by deadline). Click a number to see those emails; open one for its AI summary, intent and tasks. Press Refresh to sync Gmail.",
    "sent": "Sent: the emails in your Gmail Sent folder (needs Gmail read access).",
    "replies": "Reply Assistant: open a conversation, see what needs answering, get an AI draft reply in your tone, edit it and send. Nothing is sent until you click Send.",
    "analytics": "Analytics: sent, delivered, replied and bounced totals and rates, a comparison with the previous period, unanswered and failed emails, follow-up suggestions, AI insights, and CSV exports. Replies and bounces are detected from your Gmail threads.",
}

TOPICS = {
    "gmail connection": "AutoMail sends from your own Gmail. Connect with Google sign-in. 'Send only' access lets you send; adding 'Read your email' unlocks replies, follow-ups, Inbox, Sent, Reply Assistant and Inbox Analysis. Disconnect Gmail and Sign out are in the account menu at the bottom of the sidebar (top-right on phones).",
    "read access": "Features that need to see replies (follow-ups, analytics reply detection, Inbox, Sent, Reply Assistant, Inbox Analysis) need Gmail read access. If you see 'Read access required', reconnect Google and tick 'Read your email'.",
    "follow-ups": "A follow-up sequence is tied to one sent email. It waits, checks Gmail for a reply, sends a follow-up in the same thread, repeats up to the maximum, and stops as soon as the recipient replies. Replied or bounced recipients are never chased.",
    "smart send": "Smart Send AI: upload CSV/XLSX/XLS (max 100 rows) -> map columns -> describe your goal, tone, length, sign-off and optional attachments -> AI writes one email per person -> you review, edit, approve or exclude -> send now or schedule. You can pause writing, go back and edit the brief, and nothing is sent without your explicit confirmation.",
    "scheduling": "Pick a date and time in a time zone. Recurring options repeat the email. A scheduled email can be edited or cancelled until it is sent. Times shown are in your time zone.",
    "analytics": "Delivered means sent with no bounce notice. Replies and bounces come from your Gmail threads (checked when you open Analytics and every 15 minutes). Open tracking is opt-in and not relied on.",
    "inbox analysis": "Urgency comes from deadlines found in the email: Critical (due within 24h or overdue and actionable), High (48h), Medium (5 days), Low otherwise. New emails are not urgent by themselves.",
    "errors": "Common messages: 'Gmail sync failed' means Gmail could not be reached (retry; if it persists reconnect Google). 'Read access required' means reconnect with read permission. 'Could not reach Gmail' is usually a temporary network problem. 'You are going a bit fast' means too many Copilot requests per minute.",
    "voice": "Voice Agent: switch it on in the Copilot, speak naturally, and it answers aloud and keeps listening. A small 📮 shows while it is on. Turn it off any time. Voice input needs Chrome, Edge or Safari and microphone permission.",
    "privacy": "Your data is private to your account. Tokens are encrypted. 'Delete my data' in the footer erases your emails, schedules, templates, inbox analysis, Smart Send campaigns and Copilot chats.",
}

NOT_AVAILABLE = ("billing, subscriptions and payments; team members; pausing an already-sent bulk campaign (bulk emails send immediately; "
                 "Smart Send writing can be paused, and scheduled emails or follow-ups can be cancelled)")


def page_note(tab: str) -> str:
    tab = (tab or "").strip().lower()
    if tab == "bulk_smart":
        tab = "bulk"
    help_text = SCREEN_HELP.get(tab)
    if not help_text:
        return ""
    return f"USER IS CURRENTLY ON: {tab}. {help_text}"


def find_topic(q: str) -> str:
    q = (q or "").lower()
    hits = [f"{k}: {v}" for k, v in TOPICS.items() if k in q or any(w in q for w in k.split() if len(w) > 4)]
    if not hits:
        hits = [f"{k}: {v}" for k, v in SCREEN_HELP.items() if k in q or k in v.lower()[:40]]
    return "\n".join(hits[:4]) or "No specific help text found. Screens: " + "; ".join(SCREEN_HELP)[:900]

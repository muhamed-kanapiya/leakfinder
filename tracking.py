"""Detect analytics, ad pixels and conversion events in a page's HTML.

Reads only what is in the HTML the server returns. Tags added later through
Google Tag Manager are invisible here, so the result says when GTM is present
and the rest can't be confirmed from outside.
"""

from __future__ import annotations

import re

TOOLS = [
    # key, label, detection patterns, id pattern
    ("ga4", "Google Analytics 4",
     [r"gtag/js\?id=G-", r"gtag\(\s*['\"]config['\"]\s*,\s*['\"]G-"], r"\bG-[A-Z0-9]{6,12}\b"),
    ("gtm", "Google Tag Manager",
     [r"googletagmanager\.com/gtm\.js", r"\bGTM-[A-Z0-9]{4,9}\b"], r"\bGTM-[A-Z0-9]{4,9}\b"),
    ("google_ads", "Google Ads tag",
     [r"\bAW-\d{6,12}\b"], r"\bAW-\d{6,12}\b"),
    ("meta_pixel", "Meta Pixel",
     [r"connect\.facebook\.net/[^\"']*fbevents\.js", r"fbq\(\s*['\"]init['\"]"], r"fbq\(\s*['\"]init['\"]\s*,\s*['\"](\d{8,20})"),
    ("yandex", "Yandex Metrica",
     [r"mc\.yandex\.ru/metrika", r"\bym\(\s*\d{5,12}\s*,\s*['\"]init['\"]"], r"\bym\(\s*(\d{5,12})\s*,\s*['\"]init"),
    ("tiktok", "TikTok Pixel",
     [r"analytics\.tiktok\.com", r"\bttq\.load\("], None),
    ("linkedin", "LinkedIn Insight",
     [r"snap\.licdn\.com", r"_linkedin_partner_id"], None),
    ("microsoft_ads", "Microsoft Ads UET",
     [r"bat\.bing\.com/bat\.js", r"\buetq\b"], None),
    ("vk", "VK Ads pixel",
     [r"top-fwz1\.mail\.ru", r"vk\.com/rtrg", r"VK\.Retargeting", r"\b_tmr\b"], None),
    ("x_pixel", "X (Twitter) pixel",
     [r"static\.ads-twitter\.com/uwt\.js", r"\btwq\(\s*['\"]config"], None),
    ("pinterest", "Pinterest Tag",
     [r"s\.pinimg\.com/ct/core\.js", r"\bpintrk\("], None),
    ("snap", "Snap Pixel",
     [r"sc-static\.net/scevent", r"\bsnaptr\("], None),
    ("reddit", "Reddit Pixel",
     [r"redditstatic\.com/ads/pixel\.js", r"\brdt\(\s*['\"]init"], None),
    ("clarity", "Microsoft Clarity",
     [r"clarity\.ms/tag", r"\bclarity\(\s*['\"]"], None),
    ("hotjar", "Hotjar",
     [r"static\.hotjar\.com", r"\bhjid\b"], None),
]

AD_TAGS = ("google_ads", "meta_pixel", "tiktok", "linkedin", "microsoft_ads", "vk", "x_pixel", "pinterest", "snap", "reddit")
ANALYTICS = ("ga4", "gtm", "yandex", "clarity", "hotjar")

# Where leads go: CRMs, form builders and chat widgets seen in the page code.
CRMS = [
    ("HubSpot", r"js\.hs-scripts\.com|js\.hsforms\.net|hbspt\.forms|js\.hs-analytics\.net"),
    ("amoCRM / Kommo", r"amocrm\.(ru|com)|kommo\.com|amoforms|gso\.amocrm"),
    ("Bitrix24", r"bitrix24\.(ru|com|kz|by|ua|eu|de)|b24-form|cdn-ru\.bitrix24|crm-form"),
    ("Pipedrive", r"webforms\.pipedrive\.com|leadbooster-chat\.pipedrive"),
    ("Salesforce", r"webto\.salesforce\.com|pardot\.com|force\.com/servlet"),
    ("Zoho", r"zohopublic\.|salesiq\.zoho|crm\.zoho"),
    ("RetailCRM", r"retailcrm\.(ru|pro)"),
    ("Mailchimp", r"list-manage\.com|chimpstatic\.com"),
    ("Calendly", r"assets\.calendly\.com|calendly\.com/"),
    ("Typeform", r"embed\.typeform\.com|form\.typeform\.com"),
    ("Marquiz", r"marquiz\.(ru|io)"),
    ("Tilda forms", r"tilda\.ws/js/tilda-forms|t-form__"),
    ("Jotform", r"jotform\.com|jotfor\.ms"),
    ("Google Forms", r"docs\.google\.com/forms"),
]
CHATS = [
    ("Intercom", r"widget\.intercom\.io|intercomcdn"),
    ("JivoChat", r"code\.jivosite\.com|jivo\.(ru|chat)|code\.jivo\.ru"),
    ("Tawk.to", r"embed\.tawk\.to"),
    ("Crisp", r"client\.crisp\.chat"),
    ("Drift", r"js\.driftt\.com"),
    ("LiveChat", r"cdn\.livechatinc\.com"),
    ("Tidio", r"code\.tidio\.co"),
    ("Wazzup", r"wazzup24"),
]

CONVERSIONS = [
    ("Google Ads conversion", r"send_to['\"]?\s*[:=]\s*['\"]AW-\d+/|gtag\(\s*['\"]event['\"]\s*,\s*['\"]conversion['\"]"),
    ("Meta event", r"fbq\(\s*['\"]track['\"]\s*,\s*['\"](Lead|Purchase|CompleteRegistration|Contact|SubmitApplication|Schedule|InitiateCheckout|AddToCart|Subscribe|StartTrial)['\"]"),
    ("Yandex goal", r"reachGoal\s*\(|['\"]reachGoal['\"]"),
    ("GA4 event", r"gtag\(\s*['\"]event['\"]\s*,\s*['\"](generate_lead|purchase|sign_up|begin_checkout|form_submit|submit_lead_form|contact)['\"]"),
    ("TikTok event", r"ttq\.track\(\s*['\"](CompletePayment|SubmitForm|Contact|CompleteRegistration|PlaceAnOrder)['\"]"),
]


CONSENT = r"cookielaw\.org|onetrust|cookiebot|usercentrics|cookieyes|didomi|iubenda|termly|quantcast\.mgr|consentmanager"
BUNDLED = r"/_next/static/|/_nuxt/|/static/js/main\.|/assets/index-[a-z0-9]+\.js|webpack|/build/[a-z0-9-]+\.js|cdn\.shopify\.com/s/trekkie|segment\.com/analytics"


def detect(html: str) -> dict:
    found: dict[str, dict] = {}
    for key, label, patterns, id_pattern in TOOLS:
        if any(re.search(p, html, re.I) for p in patterns):
            ids: list[str] = []
            if id_pattern:
                for m in re.finditer(id_pattern, html):
                    ids.append(m.group(1) if m.groups() else m.group(0))
            found[key] = {"label": label, "ids": list(dict.fromkeys(ids))[:3]}
    conversions = [name for name, pattern in CONVERSIONS if re.search(pattern, html, re.I)]
    has_analytics = any(k in found for k in ANALYTICS)
    has_ad_tag = any(k in found for k in AD_TAGS)
    crm = [name for name, pattern in CRMS if re.search(pattern, html, re.I)]
    chat = [name for name, pattern in CHATS if re.search(pattern, html, re.I)]
    consent_default = bool(re.search(r"['\"]consent['\"]\s*,\s*['\"]default['\"]", html))
    consent_v2 = consent_default and bool(re.search(r"ad_user_data|ad_personalization", html))
    enhanced = bool(re.search(r"allow_enhanced_conversions|['\"]user_data['\"]\s*[:,]|enhanced_conversions", html, re.I))
    server_gtm = bool(re.search(r"https?://(?!www\.googletagmanager\.com)[a-z0-9.-]+/(gtm\.js|gtag/js)\?id=", html, re.I))
    consent = bool(re.search(CONSENT, html, re.I))
    bundled = bool(re.search(BUNDLED, html, re.I))
    return {
        "consent_manager": consent,
        # True when tags may exist but only load later (after consent or from app bundles)
        "uncertain": not found and (consent or bundled),
        "tools": found,
        "conversions": conversions,
        "has_analytics": has_analytics,
        "has_ad_tag": has_ad_tag,
        "gtm": "gtm" in found,
        "crm": crm,
        "chat": chat,
        "consent_mode": "v2" if consent_v2 else ("v1" if consent_default else None),
        "enhanced_conversions": enhanced,
        "server_side": server_gtm,
    }


def summary_line(t: dict) -> str:
    if not t["tools"]:
        if t.get("uncertain"):
            why = "after cookie consent" if t.get("consent_manager") else "from the site's app scripts"
            return ("Tracking: no tags in the page code. They may load " + why
                    + ", so check with Google Tag Assistant or Meta Pixel Helper in your browser.")
        return "Tracking: none found in the page code (no analytics, no ad pixels)."
    parts = [v["label"] for v in t["tools"].values()]
    line = "Tracking: " + ", ".join(parts)
    if t["conversions"]:
        line += "; conversion events: " + ", ".join(t["conversions"])
    elif t["gtm"]:
        line += "; conversion events may live inside Tag Manager and can't be seen from outside"
    else:
        line += "; no conversion events found"
    extras = []
    if t.get("consent_mode"):
        extras.append(f"Consent Mode {t['consent_mode']}")
    if t.get("enhanced_conversions"):
        extras.append("enhanced conversions")
    if t.get("server_side"):
        extras.append("server-side tagging")
    if extras:
        line += "; " + ", ".join(extras)
    line += "."
    if t.get("crm") or t.get("chat"):
        line += " Leads go to: " + ", ".join((t.get("crm") or []) + (t.get("chat") or [])) + "."
    return line

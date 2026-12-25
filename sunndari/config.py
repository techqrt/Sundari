from decimal import Decimal

from decouple import config


class Configurations:
    db_name = config('DB_NAME')
    db_user = config('DB_USER')
    db_password = config('DB_PASSWORD')
    db_host = config('DB_HOST')
    db_port = config('DB_PORT')
    # Strictly parsed (True/False/1/0/yes/no/on/off, case-insensitive; anything else raises at
    # startup). It used to be `False if value == 'False' else True`, so a typo such as
    # DEBUG=false silently turned debug ON in production.
    debug = config('DEBUG', cast=bool)
    pagination_count = 10
    # Largest page a client may ask for (the admin chat page loads up to 200 messages at once).
    pagination_max = 200
    # How long a service keeps counting as "new" after it goes live (the client-side "new services" popup).
    recent_service_days = 15
    # A service whose activation notification was never sent (broker down, worker crashed, a recipient failed)
    # is re-dispatched by a periodic job, but only for this long after it went live; after that it is stale news.
    service_notify_redispatch_hours = 24
    otp_expiry_minutes = 10
    # Minimum gap between two OTP requests for the same account (phone login).
    otp_resend_seconds = 60
    # Photos (profile, cover, package, portfolio) are accepted at phone-original size and re-encoded by the server; the
    # stored file is a small WebP. The limits below only protect the server from abuse (a 25 MB file, a 200-megapixel
    # image), they are not the size the app has to compress to.
    image_input_max_mb = 25
    image_max_megapixels = 60
    # The longest side of a stored image. Phone photos (12 MP is about 4000 pixels wide) are not resized at all; only
    # larger ones are brought down, keeping the aspect ratio.
    image_max_side_px = 4096
    image_quality = 82
    # 'WEBP' or 'AVIF'. WebP is what every Android and iOS version the apps run on can show; AVIF is smaller but not
    # shown by every device, so it is opt-in until the whole pipeline is known to handle it.
    image_output_format = 'WEBP'
    # Portfolio videos are accepted at phone-original size and shrunk by the server in the background (see common/video.py):
    # an H.264 + AAC MP4 no wider than 1080 pixels on its short side. The limits protect the server, they are not the size
    # the app has to compress to. Everything below only matters once ffmpeg is installed on the server.
    # Whether completing a booking needs the artist's photo of the finished service (see BookingCompletionProof). On by
    # default. Apps update later than the server: set COMPLETION_PROOF_REQUIRED=False in the server's .env until the artist
    # app that uploads the photo is out, so artists still on the old app can finish bookings, and turn it on afterwards.
    completion_proof_required = config('COMPLETION_PROOF_REQUIRED', default=True, cast=bool)
    # The online part of an advance-payment booking, as a percentage of the booking total.
    advance_payment_percent = config('ADVANCE_PAYMENT_PERCENT', default=20, cast=int)
    video_max_mb = 300
    video_max_seconds = 90
    video_short_side_px = 1080
    video_crf = 26                   # H.264 quality: lower is better and bigger; 23 is x264's own default
    video_preset = 'fast'
    video_audio_kbps = 128
    video_threads = 2                # keeps one encode from taking every core of the server
    video_probe_timeout_seconds = 20
    video_transcode_timeout_seconds = 900
    otp_max_attempts = 3
    account_lockout_attempts = 5
    account_lockout_minutes = 30
    jwt_expiry_days = 7
    slot_lock_minutes = 15
    on_my_way_window_hours = 2
    min_booking_advance_hours = 2
    # Appointments may only START on this grid (:00 and :30). It is the gap between start times, not how long a service
    # takes: a 90-minute service still starts on the half hour and simply occupies three of these steps.
    slot_interval_minutes = 30
    booking_missed_grace_hours = 2
    reschedule_response_hours = 24
    # An unpaid payment order older than this is considered abandoned (it no longer blocks a new one).
    payment_pending_window_minutes = 30
    # Version of the partner Terms + Privacy Policy an artist accepts; bump when the text changes.
    agreement_version = '1.0'
    # Public legal/contact info shown in the apps; empty until configured in the environment.
    terms_url = config('TERMS_URL', default='')
    privacy_url = config('PRIVACY_URL', default='')
    contact_email = config('CONTACT_EMAIL', default='')
    contact_phone = config('CONTACT_PHONE', default='')
    max_portfolio_items = 20
    max_saved_addresses = 5
    min_package_price = 500
    # One-time fee an artist pays before submitting their profile for review (promo codes discount it).
    # Set ARTIST_REGISTRATION_FEE in the environment to change it without a deploy; unset means 1999.
    artist_registration_fee = config('ARTIST_REGISTRATION_FEE', default='1999.00', cast=Decimal)
    commission_min = 10
    commission_max = 25
    brevo_smtp_login = config('BREVO_SMTP_LOGIN')
    brevo_smtp_key = config('BREVO_SMTP_KEY')
    default_from_email = config('DEFAULT_FROM_EMAIL', default='noreply@sunndari.in')
    google_client_id = config('GOOGLE_CLIENT_ID', default='')
    chat_message_max_length = 2000
    firebase_credentials_path = config('FIREBASE_CREDENTIALS_PATH', default='')
    razorpay_key_id = config('RAZORPAY_KEY_ID')
    razorpay_key_secret = config('RAZORPAY_KEY_SECRET')
    razorpay_currency = 'INR'
    # Emails for account notifications (booking, payment, refund, approval, support updates...). Only the transactional
    # types listed in notifications/email_channel.py are ever emailed; this is the master switch.
    email_notifications_enabled = config('EMAIL_NOTIFICATIONS_ENABLED', default=True, cast=bool)
    # Shared secret configured on the Razorpay dashboard's webhook; the webhook endpoint refuses every
    # request while it is empty (an unsigned webhook would let anyone mark payments paid).
    razorpay_webhook_secret = config('RAZORPAY_WEBHOOK_SECRET', default='')
    # Refunds owed to customers are retried with exponential backoff (60s, 120s, 240s ... capped) and
    # escalated to the admins once attempts run out.
    refund_max_attempts = 8
    refund_backoff_base_seconds = 60
    refund_backoff_max_seconds = 6 * 60 * 60
    # Payments still pending at the gateway are re-checked after this long (so a webhook or a verify call
    # that never arrived cannot leave a paid order unsettled) and are given up on after the upper bound.
    payment_reconcile_min_age_minutes = 10
    payment_reconcile_max_age_hours = 72
    # SMS gateway (HTTP GET, query-string API) used for the phone login/register OTP. Everything
    # secret or environment-specific comes from the environment; empty = gateway not configured.
    sms_gateway_url = config('SMS_GATEWAY_URL', default='')
    sms_gateway_user = config('SMS_GATEWAY_USER', default='')
    sms_gateway_password = config('SMS_GATEWAY_PASSWORD', default='')
    sms_gateway_sender_id = config('SMS_GATEWAY_SENDER_ID', default='')
    sms_gateway_route = config('SMS_GATEWAY_ROUTE', default='')
    sms_gateway_channel = config('SMS_GATEWAY_CHANNEL', default='Trans')
    sms_gateway_dcs = config('SMS_GATEWAY_DCS', default='0')
    sms_gateway_flashsms = config('SMS_GATEWAY_FLASHSMS', default='0')
    # ErrorCode the gateway returns in its JSON body when it accepted the message for sending.
    sms_gateway_success_code = config('SMS_GATEWAY_SUCCESS_CODE', default='000')
    # SMS to the admin when an artist finishes onboarding and submits for review. ADMIN_ALERT_PHONE is the only place the number lives
    # (empty = the alert is off). The wording must match the template registered with the SMS provider (DLT), so it can be changed
    # here or in the environment without a code change; {name} and {artist_id} are the only placeholders.
    admin_alert_phone = config('ADMIN_ALERT_PHONE', default='')
    sms_admin_onboarding_template = config(
        'SMS_ADMIN_ONBOARDING_TEMPLATE',
        default='Sunndari: Naye artist ne onboarding poori kar li hai. Artist: {name}, ID: {artist_id}. '
                'Kripya admin panel mein review karke approve karein. - Sunndari',
    )
    # The AI assistant (Google Gemini or OpenAI, through the backend only). Off until CHATBOT_ENABLED is set on the server. The key is
    # a secret that only ever lives in the server's environment: it is never logged and never sent to an app.
    chatbot_enabled = config('CHATBOT_ENABLED', default=False, cast=bool)
    # Which vendor answers: gemini | openai. Changed in the server's environment and applied by a restart; both stay installed, so
    # switching back is the same one-line change. An unknown value is refused when a message is sent (never a silent fallback to
    # the other vendor, which would send people's messages somewhere nobody chose).
    chatbot_provider = config('CHATBOT_PROVIDER', default='gemini')
    gemini_api_key = config('GEMINI_API_KEY', default='')
    # A stable model id from Google's models page, pinned here on purpose (never a "latest" alias): changing the model
    # is a deliberate act, since it changes cost and answers.
    gemini_model = config('GEMINI_MODEL', default='gemini-3.5-flash-lite')
    # minimal | low | medium | high. Thinking is billed as output, so a chat answer keeps it low.
    gemini_thinking_level = config('GEMINI_THINKING_LEVEL', default='low')
    gemini_max_output_tokens = config('GEMINI_MAX_OUTPUT_TOKENS', default=1024, cast=int)
    # One whole answer must fit well inside the web server's own request timeout (gunicorn's default is 30 seconds).
    gemini_timeout_seconds = config('GEMINI_TIMEOUT_SECONDS', default=20, cast=int)
    # OpenAI (used only when CHATBOT_PROVIDER=openai). The key lives only in the server's environment, like the Gemini one. There is
    # no default model on purpose: pick a stable id from OpenAI's models page and set it, since the model sets the cost and the answers.
    openai_api_key = config('OPENAI_API_KEY', default='')
    openai_model = config('OPENAI_MODEL', default='')
    # none | minimal | low | medium | high, or empty to send nothing (models without reasoning refuse the setting). Reasoning counts
    # toward OPENAI_MAX_OUTPUT_TOKENS, so a chat keeps it low and the limit generous.
    openai_reasoning_effort = config('OPENAI_REASONING_EFFORT', default='')
    openai_max_output_tokens = config('OPENAI_MAX_OUTPUT_TOKENS', default=4096, cast=int)
    openai_timeout_seconds = config('OPENAI_TIMEOUT_SECONDS', default=20, cast=int)
    chatbot_max_message_chars = 1000
    # One message may make this many tool lookups and this many calls to the model (the last call is made without tools, so it
    # must answer with what it has). Both keep one message's cost and time bounded.
    chatbot_max_tool_calls = 4
    chatbot_max_model_rounds = 3
    chatbot_search_results = 5
    # The longest a tool result may be (characters of JSON) before it is refused as too large for the model.
    chatbot_tool_result_chars = 6000
    # What of an earlier conversation goes to the model with a new message: the newest whole question-and-answer pairs that fit
    # these limits (characters stand in for tokens; Hindi and Gujarati use more tokens per character than English), and
    # each earlier answer cut to its first characters. Everything older is simply left out.
    chatbot_history_max_pairs = 10
    chatbot_history_max_chars = 6000
    chatbot_history_answer_chars = 1500
    # A conversation not used for this long is deleted by the daily clean-up (with its messages). The content-free usage log
    # that the limits count is kept just over a month, so deleting chats never frees anybody's limit.
    chatbot_retention_days = config('CHATBOT_RETENTION_DAYS', default=30, cast=int)
    chatbot_usage_log_days = 62
    # Per user per day (UTC), counting failed attempts too, and for everybody together per calendar month (UTC) in tokens
    # (what the vendor reported: input + output + thinking). The monthly figure is the spending safety net.
    chatbot_daily_messages = config('CHATBOT_DAILY_MESSAGES', default=60, cast=int)
    chatbot_monthly_token_cap = config('CHATBOT_MONTHLY_TOKEN_CAP', default=100_000_000, cast=int)
    sms_gateway_connect_timeout_seconds = 3
    sms_gateway_read_timeout_seconds = 10
    sms_otp_template = (
        'Sunndari par aapka swagat hai! Aapka SUNNDARI CODE hai: {otp} Ye agle {expiry_minutes} '
        'minutes tak valid hai. Apna account safe rakhne ke liye ise kisi ke saath share mat '
        'kariyega. - Sunndari'
    )

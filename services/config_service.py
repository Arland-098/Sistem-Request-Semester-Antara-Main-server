from datetime import datetime, timedelta, timezone

from database import get_db

WIB_TZ = timezone(timedelta(hours=7))
DATETIME_LOCAL_FMT = '%Y-%m-%dT%H:%M'


def now_wib(now: datetime | None = None) -> datetime:
    """Return current naive datetime in WIB (UTC+7)."""
    if now is None:
        return datetime.now(WIB_TZ).replace(tzinfo=None)
    if now.tzinfo is not None:
        return now.astimezone(WIB_TZ).replace(tzinfo=None)
    return now


def parse_wib_datetime(raw: str | None) -> datetime | None:
    clean = (raw or '').strip()
    if not clean:
        return None
    for fmt in (DATETIME_LOCAL_FMT, '%Y-%m-%d %H:%M', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d %H:%M:%S'):
        try:
            return datetime.strptime(clean, fmt).replace(second=0, microsecond=0)
        except ValueError:
            continue
    return None


def get_config(key: str, default: str | None = None) -> str | None:
    conn = get_db()
    try:
        row = conn.execute(
            "SELECT value FROM system_config WHERE key = ?",
            (key,),
        ).fetchone()
        return row['value'] if row else default
    finally:
        conn.close()


def set_config(key: str, value: object) -> None:
    conn = get_db()
    try:
        conn.execute(
            """
            INSERT INTO system_config (key, value) VALUES (?, ?)
            ON CONFLICT (key) DO UPDATE SET value = excluded.value
            """,
            (key, str(value)),
        )
        conn.commit()
    finally:
        conn.close()


def get_period_schedule_state() -> dict[str, str]:
    conn = get_db()
    try:
        rows = conn.execute(
            """
            SELECT key, value FROM system_config
            WHERE key IN (
                'registration_status',
                'period_control_mode',
                'auto_open_at',
                'auto_close_at',
                'auto_close_processed_for'
            )
            """
        ).fetchall()
        cfg = {r['key']: (r['value'] or '') for r in rows}
    finally:
        conn.close()

    return {
        'registration_status': cfg.get('registration_status') or 'Buka',
        'period_control_mode': cfg.get('period_control_mode') or 'manual',
        'auto_open_at': cfg.get('auto_open_at') or '',
        'auto_close_at': cfg.get('auto_close_at') or '',
        'auto_close_processed_for': cfg.get('auto_close_processed_for') or '',
    }


def sync_registration_schedule(now: datetime | None = None) -> str:
    """Evaluate automatic WIB open/close schedule and sync registration_status if mode is 'auto'."""
    state = get_period_schedule_state()
    current_status = state['registration_status']
    if state['period_control_mode'] != 'auto':
        return current_status

    open_dt = parse_wib_datetime(state['auto_open_at'])
    close_dt = parse_wib_datetime(state['auto_close_at'])
    if not open_dt or not close_dt or close_dt <= open_dt:
        return current_status

    current_wib = now_wib(now)
    if open_dt <= current_wib < close_dt:
        if current_status != 'Buka':
            set_config('registration_status', 'Buka')
        return 'Buka'

    if current_wib < open_dt:
        if current_status != 'Tutup':
            set_config('registration_status', 'Tutup')
        return 'Tutup'

    # current_wib >= close_dt -> auto close & mark classes once for this close timestamp
    if current_status != 'Tutup' or state['auto_close_processed_for'] != state['auto_close_at']:
        from services.course_service import close_registration_and_mark_classes

        close_registration_and_mark_classes()
        set_config('auto_close_processed_for', state['auto_close_at'])
    return 'Tutup'


def set_manual_registration_status(status: str) -> tuple[int, int] | None:
    """Force-set registration status ('Buka' or 'Tutup') and clear any active automatic schedule."""
    set_config('period_control_mode', 'manual')
    set_config('auto_open_at', '')
    set_config('auto_close_at', '')
    set_config('auto_close_processed_for', '')

    if status == 'Tutup':
        from services.course_service import close_registration_and_mark_classes

        return close_registration_and_mark_classes()

    set_config('registration_status', 'Buka')
    return None


def save_auto_registration_schedule(
    open_at: str,
    close_at: str,
    now: datetime | None = None,
) -> tuple[bool, str]:
    """Validate and activate automatic WIB open & close schedule (close_at must be > open_at)."""
    open_dt = parse_wib_datetime(open_at)
    close_dt = parse_wib_datetime(close_at)
    if not open_dt or not close_dt:
        return False, "Waktu buka otomatis dan waktu tutup otomatis (WIB) wajib diisi keduanya."

    if close_dt <= open_dt:
        return (
            False,
            "Peringatan: Waktu tutup otomatis harus lebih dari waktu buka otomatis.",
        )

    norm_open = open_dt.strftime(DATETIME_LOCAL_FMT)
    norm_close = close_dt.strftime(DATETIME_LOCAL_FMT)
    set_config('period_control_mode', 'auto')
    set_config('auto_open_at', norm_open)
    set_config('auto_close_at', norm_close)
    set_config('auto_close_processed_for', '')

    effective_status = sync_registration_schedule(now=now)
    return (
        True,
        f"Jadwal otomatis aktif (Buka: {open_dt.strftime('%d/%m/%Y %H:%M')} WIB, "
        f"Tutup: {close_dt.strftime('%d/%m/%Y %H:%M')} WIB). Status saat ini: {effective_status.upper()}.",
    )

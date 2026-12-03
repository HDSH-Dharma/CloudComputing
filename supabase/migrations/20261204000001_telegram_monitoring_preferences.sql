alter table public.profiles
  add column telegram_snapshot_mode text not null default 'warning'
    check (telegram_snapshot_mode in ('off', 'all', 'warning', 'gemini')),
  add column telegram_include_telemetry boolean not null default false;

grant update (telegram_snapshot_mode, telegram_include_telemetry)
  on public.profiles to authenticated;

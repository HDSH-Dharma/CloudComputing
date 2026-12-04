-- Every page refreshes when the user's own rows change (another tab, the Telegram bot, an Edge Function).
-- Realtime applies each table's RLS, so a user only receives their own rows.
do $$
declare
  t text;
begin
  foreach t in array array['profiles', 'printers', 'spools', 'spool_weighins', 'gcode_files', 'print_jobs',
                           'ai_chat_sessions', 'ai_chat_messages'] loop
    if not exists (select 1 from pg_publication_tables where pubname = 'supabase_realtime' and schemaname = 'public' and tablename = t) then
      execute format('alter publication supabase_realtime add table public.%I', t);
    end if;
  end loop;
end;
$$;

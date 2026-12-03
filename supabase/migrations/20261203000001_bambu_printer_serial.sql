-- Bambu LAN MQTT uses the printer serial in its device/{serial}/report topic.
alter table public.printers
  add column serial_number text check (serial_number is null or length(serial_number) between 1 and 32);

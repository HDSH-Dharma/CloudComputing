-- gcode-parse downloads the whole file into Edge Function memory (about 256 MB), so 200 MB files could crash it.
update storage.buckets set file_size_limit = 104857600 where id = 'gcode';  -- 100 MB

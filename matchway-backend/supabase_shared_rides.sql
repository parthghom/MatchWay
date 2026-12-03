-- Apply before enabling dynamic routing. Existing legacy rows remain valid.
ALTER TABLE public.rides ADD COLUMN IF NOT EXISTS shared_details jsonb;

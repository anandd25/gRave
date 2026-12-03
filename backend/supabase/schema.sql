-- gRave accounts + sound library. Run in Supabase: Dashboard > SQL Editor > New query > paste > Run.
-- Safe to run again (it only adds what is missing), including on projects created with the older version.

-- ---- accounts --------------------------------------------------------------------
create table if not exists public.app_users (
  id            uuid primary key default gen_random_uuid(),
  username      text not null unique check (username ~ '^[a-z0-9_.-]{3,24}$'),  -- stored lowercase
  password_hash text not null,                                                  -- scrypt, never plain text
  created_at    timestamptz not null default now()
);

-- ---- saved presets -----------------------------------------------------------------
create table if not exists public.presets (
  id          uuid primary key default gen_random_uuid(),
  name        text not null check (char_length(name) between 1 and 40),
  description text not null default '' check (char_l  ength(description) <= 200),
  instrument  text not null,              -- catalog id (e.g. 'piano') or 'custom'
  kind        text not null check (kind in ('hits', 'melodic', 'chords', 'sustained')),
  role        text not null check (role in ('bass', 'drums', 'melody', 'chords', 'texture', 'fx')),
  params      jsonb not null default '{}'::jsonb,   -- catalog instrument settings
  fx          jsonb not null default '{}'::jsonb,   -- pitch, pan, reverb, filters, drive
  patch       jsonb,                                -- synth recipe when instrument = 'custom'
  created_at  timestamptz not null default now()
);

-- Each preset belongs to one account; deleting the account deletes its presets.
alter table public.presets
  add column if not exists user_id uuid references public.app_users (id) on delete cascade;

drop index if exists presets_created_at_idx;
create index if not exists presets_user_created_idx on public.presets (user_id, created_at desc);

-- ---- access ------------------------------------------------------------------------
-- Row Level Security on, with NO policies: the browser (publishable key) can't read or write
-- either table. Only the gRave backend, using the secret key, can, and it checks who is logged in.
alter table public.app_users enable row level security;
alter table public.presets   enable row level security;

-- The secret key acts as the service_role. Grant it access explicitly, in case
-- "default privileges for new entities" is turned off for the Data API in this project.
grant select, insert on table public.app_users to service_role;
grant select, insert, delete on table public.presets to service_role;

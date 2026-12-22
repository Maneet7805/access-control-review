-- planted/rows-01-profiles, vulnerable side, with its users and rows moved to ../seed.sql.
create table public.profiles (
  id uuid primary key default gen_random_uuid(),
  owner_id uuid not null references auth.users (id),
  email text not null,
  bio text
);

-- Planted flaw (R1, R2): row level security is never enabled on profiles.

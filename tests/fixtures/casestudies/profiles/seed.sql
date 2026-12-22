insert into auth.users (id, email) values
  ('00000000-0000-0000-0000-000000000001', 'a@example.test'),
  ('00000000-0000-0000-0000-000000000002', 'b@example.test');

insert into public.profiles (owner_id, email, bio) values
  ('00000000-0000-0000-0000-000000000001', 'a@example.test', 'bio of A'),
  ('00000000-0000-0000-0000-000000000002', 'b@example.test', 'bio of B');

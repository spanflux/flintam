-- The games FlintAM invents when nobody gives it a goal: every game it learned or made, and what became
-- of each night's ideas. Anyone can read these two tables, the page does. Only the nightly job writes them
-- (src/flint/nightly/run.py, with the service role). A night of the job keeps one new game or none; the
-- days before it was built made more, and not all of those are shown (Dec 10: 23 made, the best 13 shown).

create table public.invention_nights (
  day date primary key,
  from_games text[] not null check (cardinality(from_games) between 1 and 40),
  ideas int not null check (ideas between 0 and 1000000),
  passed int not null check (passed between 0 and ideas),
  made int not null check (made between 0 and passed), -- the games to see are those born on this day
  skipped jsonb not null default '{}' check (jsonb_typeof(skipped) = 'object')
);

create table public.invented_games (
  id text primary key check (id ~ '^[a-z]{1,20}(-[0-9]{1,4})*$' and length(id) <= 900), -- keys-1-2: the second game out of the first one out of keys
  family text not null check (family ~ '^[a-z]{1,20}$'),
  parent text references public.invented_games (id),
  number int not null check (number between 0 and 1000000), -- 0: it learned this one by playing
  name text not null check (length(name) between 1 and 40),
  sentence text not null check (length(sentence) between 1 and 44), -- the one rule it changed; more doesn't fit one line
  born date references public.invention_nights (day), -- no day: it learned this one
  ideas int check (ideas between 1 and 1000000),
  fewest int[] check (cardinality(fewest) = 3 and 1 <= all (fewest)),
  things jsonb not null check (jsonb_typeof(things) = 'object'),
  rules text not null check (length(rules) between 1 and 8000),
  check ((parent is null) = (number = 0)),
  check (number = 0 or (born is not null and fewest is not null))
);
create unique index invented_games_number on public.invented_games (number) where number > 0;
create index invented_games_parent on public.invented_games (parent);
create index invented_games_born on public.invented_games (born);

alter table public.invented_games enable row level security;
alter table public.invention_nights enable row level security;
revoke all on public.invented_games, public.invention_nights from public, anon, authenticated;
grant select on public.invented_games, public.invention_nights to anon, authenticated;
grant select, insert, delete on public.invented_games, public.invention_nights to service_role;
create policy "anyone reads the games" on public.invented_games for select to anon, authenticated using (true);
create policy "anyone reads the nights" on public.invention_nights for select to anon, authenticated using (true);

-- "Would you play it again?", asked after a game is won. The page's function (again) calls invention_answer with
-- the service role; no client role can read or write the answers. One row per answer and nothing about the person,
-- at most 60 a minute and 2,000 a day (UTC), like the goals (20261225200000_goals.sql).
create table public.invention_answers (
  id bigint generated always as identity primary key,
  game text not null references public.invented_games (id),
  level int not null check (level between 1 and 3),
  again boolean not null,
  at timestamptz not null default now()
);
create index invention_answers_at on public.invention_answers (at);
create index invention_answers_game on public.invention_answers (game);
alter table public.invention_answers enable row level security;
revoke all on public.invention_answers from public, anon, authenticated;

create function public.invention_answer(p_game text, p_level int, p_again boolean)
returns void language plpgsql security definer set search_path = '' as $$
begin
  if (select count(*) from public.invention_answers where at > now() - interval '1 minute') >= 60 then
    raise exception 'too many answers this minute';
  end if;
  if (select count(*) from public.invention_answers where at >= date_trunc('day', now(), 'UTC')) >= 2000 then
    raise exception 'too many answers today';
  end if;
  insert into public.invention_answers (game, level, again) values (p_game, p_level, p_again);
end; $$;

revoke all on function public.invention_answer(text, int, boolean) from public, anon, authenticated;
grant execute on function public.invention_answer(text, int, boolean) to service_role;

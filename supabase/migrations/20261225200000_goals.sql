-- Goals people give FlintAM on flintam.com/goal, to count the first 100 of them (docs/first-100-goals.md).
-- The page's function (goal) checks each one and calls goal_save with the service role; no client role can
-- read or write the table. One row per goal on a board, with the first time and how often, and nothing
-- about the person. At most 60 new rows a minute and 2,000 a day (UTC), so a flood can't fill the database,
-- and one that tries only blocks the rest of its own day.

create table public.goals (
  id bigint generated always as identity primary key,
  game text not null check (game in ('keys', 'push', 'bridge')),
  board text not null check (length(board) = 39),
  wishes text not null check (length(wishes) between 1 and 40),
  version int not null check (version between 1 and 999),
  said text not null check (said in ('worked', 'failed', 'no way', 'not sure')),
  moves int not null check (moves between 0 and 1000),
  thoughts int not null check (thoughts between 0 and 20000),
  first timestamptz not null default now(),
  times int not null default 1,
  unique (game, board, wishes, version, said)
);
create index on public.goals (first);
alter table public.goals enable row level security;
revoke all on public.goals from public, anon, authenticated;

create function public.goal_save(p_game text, p_board text, p_wishes text, p_version int, p_said text, p_moves int, p_thoughts int)
returns void language plpgsql security definer set search_path = '' as $$
begin
  update public.goals set times = least(times, 1000000) + 1
  where game = p_game and board = p_board and wishes = p_wishes and version = p_version and said = p_said;
  if found then return; end if;
  if (select count(*) from public.goals where first > now() - interval '1 minute') >= 60 then
    raise exception 'too many goals this minute';
  end if;
  if (select count(*) from public.goals where first >= date_trunc('day', now(), 'UTC')) >= 2000 then
    raise exception 'too many goals today';
  end if;
  insert into public.goals (game, board, wishes, version, said, moves, thoughts)
  values (p_game, p_board, p_wishes, p_version, p_said, p_moves, p_thoughts)
  on conflict (game, board, wishes, version, said) do update set times = public.goals.times + 1;
end; $$;

revoke all on function public.goal_save(text, text, text, int, text, int, int) from public, anon, authenticated;
grant execute on function public.goal_save(text, text, text, int, text, int, int) to service_role;

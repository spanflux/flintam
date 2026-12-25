-- Tests for the goals from flintam.com/goal (20261225200000_goals.sql), rolled back.
begin;
create temp table ok (name text, pass boolean);
grant all on ok to public;
create temp table b as select E'K..#..G\n...#...\n...D...\n...#...\nP..#...'::text as board;
grant select on b to public;

set local role service_role;
select public.goal_save('keys', (select board from b), 'open hand', 1, 'no way', 0, 60) from generate_series(1, 3);
select public.goal_save('keys', (select board from b), 'open', 1, 'worked', 9, 26);
select public.goal_save('keys', (select board from b), 'open', 1, 'failed', 9, 26);
reset role;
insert into ok select 'the same goal is one row and counts how often', count(*) = 1 and max(times) = 3 from public.goals where wishes = 'open hand';
insert into ok select 'a different answer to the same goal shows up as its own row', count(*) = 2 from public.goals where wishes = 'open';
insert into ok select 'nothing about the person has a place',
  array_agg(column_name::text order by column_name::text) = array['board', 'first', 'game', 'id', 'moves', 'said', 'thoughts', 'times', 'version', 'wishes']
  from information_schema.columns where table_schema = 'public' and table_name = 'goals';

do $$ declare r text; f boolean; begin
  foreach r in array array['anon', 'authenticated'] loop
    execute format('set local role %I', r);
    begin perform public.goal_save('keys', (select board from b), 'green', 1, 'worked', 1, 1); f := false; exception when insufficient_privilege then f := true; end;
    insert into ok values (r || ' cannot save a goal', f);
    begin perform 1 from public.goals; f := false; exception when insufficient_privilege then f := true; end;
    insert into ok values (r || ' cannot read the goals', f);
    begin insert into public.goals (game, board, wishes, version, said, moves, thoughts) values ('keys', (select board from b), 'x', 1, 'worked', 1, 1); f := false; exception when insufficient_privilege then f := true; end;
    insert into ok values (r || ' cannot write the goals', f);
    reset role;
  end loop;
end $$;
insert into ok select 'row security is on', relrowsecurity from pg_class where oid = 'public.goals'::regclass;

do $$ declare f boolean; n int; begin
  begin perform public.goal_save('chess', (select board from b), 'open', 1, 'worked', 1, 1); f := false; exception when check_violation then f := true; end;
  insert into ok values ('an unknown game is refused', f);
  begin perform public.goal_save('keys', 'short', 'open', 1, 'worked', 1, 1); f := false; exception when check_violation then f := true; end;
  insert into ok values ('a board of another size is refused', f);
  delete from public.goals;
  for i in 1..60 loop perform public.goal_save('keys', (select board from b), 'w' || i, 1, 'worked', 1, 1); end loop;
  begin perform public.goal_save('keys', (select board from b), 'w61', 1, 'worked', 1, 1); f := false; exception when raise_exception then f := true; end;
  insert into ok values ('the 61st new goal in a minute waits', f);
  perform public.goal_save('keys', (select board from b), 'w60', 1, 'worked', 1, 1);
  select times into n from public.goals where wishes = 'w60';
  insert into ok values ('a goal that is known still counts then', n = 2);
  update public.goals set first = now() - interval '2 days';
  insert into public.goals (game, board, wishes, version, said, moves, thoughts, first)
    select 'push', lpad(i::text, 39, '.'), 'all', 1, 'worked', 1, 1, date_trunc('day', now(), 'UTC') - interval '1 second' from generate_series(1, 30000) i;
  perform public.goal_save('keys', (select board from b), 'today', 1, 'worked', 1, 1);
  insert into ok select 'a flood on an earlier day blocks nothing today', count(*) = 1 from public.goals where wishes = 'today';
  insert into public.goals (game, board, wishes, version, said, moves, thoughts, first)
    select 'bridge', lpad(i::text, 39, '.'), 'me', 1, 'worked', 1, 1, date_trunc('day', now(), 'UTC') from generate_series(1, 1999) i;
  begin perform public.goal_save('keys', (select board from b), 'last', 1, 'worked', 1, 1); f := false; exception when raise_exception then f := true; end;
  insert into ok values ('at most 2,000 new goals a day', f);
end $$;

select * from ok order by pass, name;
rollback;

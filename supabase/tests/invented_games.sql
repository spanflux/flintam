-- Tests for the invented games (20261226160000_invented_games.sql), rolled back.
begin;
create temp table ok (name text, pass boolean);
grant all on ok to public;
delete from public.invention_answers; delete from public.invented_games; delete from public.invention_nights;

set local role service_role;
insert into public.invention_nights (day, from_games, ideas, passed, made) values ('2026-12-27', '{t}', 844, 5, 1);
insert into public.invention_nights (day, from_games, ideas, passed, made) values ('2026-12-28', '{t,t-1}', 700, 3, 0);
insert into public.invented_games (id, family, number, name, sentence, things, rules) values ('t', 't', 0, 'Keys', 'A key opens the door', '{"c0": "floor"}', 'game T');
insert into public.invented_games (id, family, parent, number, name, sentence, born, ideas, fewest, things, rules)
  values ('t-1', 't', 't', 1, 'Invention 1', 'Walk into a wall and it breaks', '2026-12-27', 844, '{9,12,15}', '{"c0": "floor"}', 'game T1');
reset role;

do $$ declare r text; f boolean; n int; begin
  foreach r in array array['anon', 'authenticated'] loop
    execute format('set local role %I', r);
    select count(*) into n from public.invented_games; insert into ok values (r || ' reads the games', n = 2);
    select count(*) into n from public.invention_nights; insert into ok values (r || ' reads the nights, the empty one too', n = 2);
    begin insert into public.invented_games (id, family, number, name, sentence, things, rules) values ('u', 'u', 0, 'x', 'x', '{}', 'x'); f := false; exception when insufficient_privilege then f := true; end;
    insert into ok values (r || ' cannot add a game', f);
    begin update public.invented_games set name = 'x'; f := false; exception when insufficient_privilege then f := true; end;
    insert into ok values (r || ' cannot change a game', f);
    begin delete from public.invention_nights; f := false; exception when insufficient_privilege then f := true; end;
    insert into ok values (r || ' cannot delete a night', f);
    reset role;
  end loop;
end $$;
insert into ok select 'row security is on', bool_and(relrowsecurity) from pg_class where oid in ('public.invented_games'::regclass, 'public.invention_nights'::regclass, 'public.invention_answers'::regclass);

do $$ declare f boolean; begin
  begin insert into public.invented_games (id, family, parent, number, name, sentence, born, fewest, things, rules) values ('t-2', 't', 't', 2, 'x', repeat('x', 45), '2026-12-28', '{1,2,3}', '{}', 'x'); f := false; exception when check_violation then f := true; end;
  insert into ok values ('a sentence that needs two lines is refused', f);
  begin insert into public.invented_games (id, family, parent, number, name, sentence, born, fewest, things, rules) values ('t-2', 't', 't', 1, 'x', 'x', '2026-12-28', '{1,2,3}', '{}', 'x'); f := false; exception when unique_violation then f := true; end;
  insert into ok values ('no two inventions have the same number', f);
  begin insert into public.invented_games (id, family, parent, number, name, sentence, born, fewest, things, rules) values ('t-2', 't', 'gone', 2, 'x', 'x', '2026-12-28', '{1,2,3}', '{}', 'x'); f := false; exception when foreign_key_violation then f := true; end;
  insert into ok values ('a game grows out of a game that exists', f);
  begin insert into public.invention_nights (day, from_games, ideas, passed, made) values ('2026-12-28', '{t}', 1, 1, 0); f := false; exception when unique_violation then f := true; end;
  insert into ok values ('one night a day', f);
  begin insert into public.invented_games (id, family, parent, number, name, sentence, born, fewest, things, rules) values ('t-2', 't', 't', 2, 'x', 'x', '2026-12-29', '{1,2,3}', '{}', 'x'); f := false; exception when foreign_key_violation then f := true; end;
  insert into ok values ('a game belongs to a night that was saved', f);
  begin delete from public.invention_nights where day = '2026-12-27'; f := false; exception when foreign_key_violation then f := true; end;
  insert into ok values ('a night with a game cannot vanish under it', f);
  begin insert into public.invention_nights (day, from_games, ideas, passed, made) values ('2026-12-29', '{t}', 10, 1, 2); f := false; exception when check_violation then f := true; end;
  insert into ok values ('a night cannot make more games than passed', f);
  begin insert into public.invention_nights (day, from_games, ideas, passed, made) values ('2026-12-29', '{}', 10, 1, 0); f := false; exception when check_violation then f := true; end;
  insert into ok values ('a night starts from something', f);
  begin insert into public.invented_games (id, family, parent, number, name, sentence, born, fewest, things, rules) values ('t-2', 't', 't', 2, 'x', 'x', '2026-12-28', '{}', '{}', 'x'); f := false; exception when check_violation then f := true; end;
  insert into ok values ('an invention has its three levels', f);
  begin insert into public.invented_games (id, family, parent, number, name, sentence, born, fewest, things, rules) values ('t-1' || repeat('-1', 199), 't', 't-1', 3, 'x', 'x', '2026-12-28', '{1,2,3}', '{}', 'x'); f := true; delete from public.invented_games where number = 3; exception when check_violation then f := false; end;
  insert into ok values ('a game can have 200 generations before it', f);
  begin insert into public.invented_games (id, family, parent, number, name, sentence, born, fewest, things, rules) values ('t-1; drop', 't', 't', 3, 'x', 'x', '2026-12-28', '{1,2,3}', '{}', 'x'); f := false; exception when check_violation then f := true; end;
  insert into ok values ('a name is a family and numbers, nothing else', f);
end $$;

-- Would people play a game again?
set local role service_role;
select public.invention_answer('t-1', 1, true); select public.invention_answer('t-1', 3, false); select public.invention_answer('t', 2, true);
reset role;
insert into ok select 'every answer is a row of its own', count(*) = 2 and count(*) filter (where again) = 1 from public.invention_answers where game = 't-1';
insert into ok select 'an answer says nothing about the person', array_agg(column_name::text order by column_name::text) = array['again', 'at', 'game', 'id', 'level']
  from information_schema.columns where table_schema = 'public' and table_name = 'invention_answers';
do $$ declare r text; f boolean; begin
  foreach r in array array['anon', 'authenticated'] loop
    execute format('set local role %I', r);
    begin perform public.invention_answer('t-1', 1, true); f := false; exception when insufficient_privilege then f := true; end;
    insert into ok values (r || ' cannot answer past the function', f);
    begin perform 1 from public.invention_answers; f := false; exception when insufficient_privilege then f := true; end;
    insert into ok values (r || ' cannot read the answers', f);
    begin insert into public.invention_answers (game, level, again) values ('t-1', 1, true); f := false; exception when insufficient_privilege then f := true; end;
    insert into ok values (r || ' cannot write the answers', f);
    reset role;
  end loop;
end $$;
do $$ declare f boolean; n int; begin
  begin perform public.invention_answer('t-9', 1, true); f := false; exception when foreign_key_violation then f := true; end;
  insert into ok values ('an answer to a game that does not exist is refused', f);
  begin perform public.invention_answer('t-1', 4, true); f := false; exception when check_violation then f := true; end;
  insert into ok values ('there is no fourth level', f);
  begin perform public.invention_answer('t-1', 1, null); f := false; exception when not_null_violation then f := true; end;
  insert into ok values ('an answer is yes or no', f);
  begin delete from public.invented_games where id = 't-1'; f := false; exception when foreign_key_violation then f := true; end;
  insert into ok values ('a game that people answered cannot vanish', f);
  delete from public.invention_answers;
  for i in 1..60 loop perform public.invention_answer('t-1', 1, true); end loop;
  begin perform public.invention_answer('t-1', 1, true); f := false; exception when raise_exception then f := true; end;
  insert into ok values ('at most 60 answers a minute', f);
  delete from public.invention_answers;
  insert into public.invention_answers (game, level, again, at) select 't-1', 1, true, date_trunc('day', now(), 'UTC') - interval '1 second' from generate_series(1, 2000);
  perform public.invention_answer('t-1', 1, true); select count(*) into n from public.invention_answers;
  insert into ok values ('yesterday''s flood does not block today', n = 2001);
  update public.invention_answers set at = greatest(date_trunc('day', now(), 'UTC'), now() - interval '2 minutes') where id <> (select max(id) from public.invention_answers);
  begin perform public.invention_answer('t-1', 1, true); f := false; exception when raise_exception then f := true; end;
  insert into ok values ('at most 2,000 answers a day', f);
end $$;

select * from ok order by pass, name;
rollback;

-- Install in a dedicated Supabase project with http, pg_cron and Vault available.
create schema if not exists notifier;
revoke all on schema notifier from public, anon, authenticated;
alter default privileges in schema notifier revoke execute on functions from public;

create table if not exists notifier.destination (
    singleton boolean primary key default true check (singleton),
    guild_id text not null check (guild_id ~ '^[0-9]{15,20}$'),
    channel_id text not null check (channel_id ~ '^[0-9]{15,20}$'),
    bot_id text not null check (bot_id ~ '^[0-9]{15,20}$'),
    role_id text not null check (role_id ~ '^[0-9]{15,20}$' and role_id <> guild_id),
    enabled boolean not null default false
);
create table if not exists notifier.sources (
    id text primary key check (id ~ '^UC[A-Za-z0-9_-]{22}$'),
    name text not null, last_attempt timestamptz, last_success timestamptz,
    live_count integer, last_error text
);
create table if not exists notifier.deliveries (
    channel_id text not null, video_id text not null, discord_message_id text,
    status text not null check (status in ('baseline','sent','found','mention_missing')),
    created_at timestamptz not null default now(), primary key (channel_id,video_id)
);

create or replace function notifier.live_ids(html text, owner_id text)
returns text[] language plpgsql immutable strict set search_path = pg_catalog as $$
declare
    payload jsonb; cards jsonb; entry jsonb; video jsonb; badge jsonb; vid text;
    recognized integer := 0; result text[] := '{}';
begin
    if octet_length(html) > 8000000 then raise exception 'Page size limit'; end if;
    payload := rtrim(btrim(split_part((regexp_split_to_array(html,'(?:var\s+)?ytInitialData\s*=\s*'))[2],'</script>',1)),';')::jsonb;
    if payload #>> '{metadata,channelMetadataRenderer,externalId}' is distinct from owner_id then
        raise exception 'YouTube channel identity mismatch';
    end if;
    select tab #> '{tabRenderer,content,richGridRenderer,contents}' into cards
    from jsonb_array_elements(payload #> '{contents,twoColumnBrowseResultsRenderer,tabs}') tab
    where tab #>> '{tabRenderer,selected}'='true' and tab #>> '{tabRenderer,title}'='Live';
    for entry in select value #> '{richItemRenderer,content}' from jsonb_array_elements(cards) loop
        if entry #>> '{lockupViewModel,contentType}'='LOCKUP_CONTENT_TYPE_VIDEO' then
            video := entry->'lockupViewModel'; vid := video->>'contentId'; badge := video->'contentImage';
        elsif entry ? 'videoRenderer' then
            video := entry->'videoRenderer'; vid := video->>'videoId';
            badge := jsonb_build_array(video->'badges',video->'thumbnailOverlays');
        else
            continue;
        end if;
        if vid is null or vid !~ '^[A-Za-z0-9_-]{11}$' then raise exception 'Invalid video ID'; end if;
        recognized := recognized+1;
        if jsonb_path_exists(badge,'$.** ? (@.badgeStyle == "THUMBNAIL_OVERLAY_BADGE_STYLE_LIVE" || @.style == "BADGE_STYLE_TYPE_LIVE_NOW" || @.style == "LIVE")')
            and not vid=any(result) then result := array_append(result,vid); end if;
    end loop;
    if recognized=0 then raise exception 'No recognizable YouTube cards'; end if;
    return result;
end $$;

create or replace function notifier.message_body(source_name text, video_id text, role_id text)
returns jsonb language sql immutable strict set search_path = pg_catalog as $$
    select jsonb_build_object('content','<@&'||role_id||'> 🔴 '||source_name||' is live on YouTube!'||chr(10)||'https://www.youtube.com/watch?v='||video_id,
        'allowed_mentions',jsonb_build_object('parse','[]'::jsonb,'roles',jsonb_build_array(role_id)),
        'nonce','live-'||video_id,'enforce_nonce',true)
$$;

create or replace function notifier.discord(path text, body jsonb default null)
returns jsonb language plpgsql set search_path = pg_catalog as $$
declare res extensions.http_response; token text;
begin
    select decrypted_secret into strict token from vault.decrypted_secrets where name='livestream_discord';
    select * into res from extensions.http((case when body is null then 'GET' else 'POST' end,
        'https://discord.com/api/v10'||path,array[extensions.http_header('Authorization','Bot '||token),
        extensions.http_header('User-Agent','DiscordBot (channel-live-notifier, 1.0)')],
        case when body is not null then 'application/json' end,body::text)::extensions.http_request);
    if res.status not in (200,201) then raise exception 'Discord HTTP %',res.status; end if;
    return res.content::jsonb;
end $$;

create or replace function notifier.check_destination(dest notifier.destination)
returns void language plpgsql set search_path=pg_catalog as $$
declare
    ch jsonb := notifier.discord('/channels/'||dest.channel_id);
    roles jsonb := notifier.discord('/guilds/'||dest.guild_id||'/roles');
    member jsonb := notifier.discord('/guilds/'||dest.guild_id||'/members/'||dest.bot_id);
    target jsonb; perms bigint; add_bits bigint; remove_bits bigint; layer integer;
    required bigint := 1024|2048|65536;
begin
    if ch->>'id' is distinct from dest.channel_id or ch->>'guild_id' is distinct from dest.guild_id
        or ch->>'type' not in ('0','5') or member#>>'{user,id}' is distinct from dest.bot_id then
        raise exception 'Discord destination mismatch';
    end if;
    select value into target from jsonb_array_elements(roles) where value->>'id'=dest.role_id;
    if target is null or dest.guild_id=dest.role_id then raise exception 'Missing alert role'; end if;
    if target->>'mentionable'='false' then required:=required|131072; end if;
    select coalesce(bit_or((value->>'permissions')::bigint),0) into perms from jsonb_array_elements(roles)
        where value->>'id'=dest.guild_id or (member->'roles') ? (value->>'id');
    if perms & 8=8 then return; end if;
    for layer in 0..2 loop
        select coalesce(bit_or((value->>'allow')::bigint),0), coalesce(bit_or((value->>'deny')::bigint),0)
            into add_bits,remove_bits from jsonb_array_elements(ch->'permission_overwrites') where
            case layer when 0 then value->>'type'='0' and value->>'id'=dest.guild_id
                       when 1 then value->>'type'='0' and (member->'roles') ? (value->>'id')
                       else value->>'type'='1' and value->>'id'=dest.bot_id end;
        perms := (perms & ~remove_bits) | add_bits;
    end loop;
    if perms & required <> required then raise exception 'Discord destination permission missing'; end if;
end $$;

create or replace function notifier.announce(dest notifier.destination, source_name text, vid text)
returns void language plpgsql set search_path = pg_catalog as $$
declare page jsonb; prior text; posted jsonb; offst integer := 0; outcome text;
begin
    if not dest.enabled or exists(select 1 from notifier.deliveries where channel_id=dest.channel_id and video_id=vid) then return; end if;
    perform notifier.check_destination(dest);
    -- Reconcile a successful Discord write if a previous HTTP response or database commit was lost.
    loop
        page := notifier.discord('/guilds/'||dest.guild_id||'/messages/search?channel_id='||dest.channel_id||
                           '&author_id='||dest.bot_id||'&has=link&limit=25&offset='||offst);
        select msg->>'id' into prior from jsonb_array_elements(page->'messages') grp
            cross join lateral jsonb_array_elements(grp) msg where msg->>'channel_id'=dest.channel_id
            and msg#>>'{author,id}'=dest.bot_id and ('https://www.youtube.com/watch?v='||vid)=any(regexp_split_to_array(msg->>'content','\s+')) limit 1;
        exit when prior is not null;
        if (page->>'doing_deep_historical_index')::boolean then raise exception 'Discord search indexing'; end if;
        exit when offst+25 >= (page->>'total_results')::integer;
        offst := offst+25;
        if offst>9975 then raise exception 'Discord search pagination limit'; end if;
    end loop;
    if prior is not null then outcome:='found';
    else
        posted:=notifier.discord('/channels/'||dest.channel_id||'/messages',notifier.message_body(source_name,vid,dest.role_id));
        if posted->>'channel_id' is distinct from dest.channel_id or posted->>'id' is null then
            raise exception 'Unverified Discord delivery';
        end if;
        prior:=posted->>'id';
        outcome:=case when (posted->'mention_roles') ? dest.role_id then 'sent' else 'mention_missing' end;
    end if;
    insert into notifier.deliveries(channel_id,video_id,discord_message_id,status) values(dest.channel_id,vid,prior,outcome);
end $$;

create or replace function notifier.current_live_ids(source_id text)
returns text[] language plpgsql set search_path = pg_catalog as $$
declare res extensions.http_response; attempt integer;
begin
    for attempt in 1..2 loop
        select * into res from extensions.http(('GET','https://www.youtube.com/channel/'||source_id||'/streams?hl=en',
            array[extensions.http_header('User-Agent','Mozilla/5.0'),extensions.http_header('Accept-Language','en-US,en;q=0.8')],
            null,null)::extensions.http_request);
        if res.status<>200 then raise exception 'YouTube HTTP %',res.status; end if;
        begin
            return notifier.live_ids(res.content,source_id);
        exception when raise_exception or invalid_text_representation then
            -- Retry one incomplete page. Both responses must pass the same identity and live-badge checks.
            if attempt=2 then raise; end if;
        end;
    end loop;
    raise exception 'Unable to verify source';
end $$;

create or replace function notifier.run_once()
returns void language plpgsql set search_path = pg_catalog as $$
declare dest notifier.destination; src notifier.sources; vids text[]; vid text;
begin
    if not pg_try_advisory_xact_lock(410034865) then return; end if;
    select * into strict dest from notifier.destination;
    for src in select * from notifier.sources order by id loop
        begin
            vids:=notifier.current_live_ids(src.id);
            foreach vid in array vids loop
                perform notifier.announce(dest,src.name,vid);
            end loop;
            update notifier.sources set last_attempt=clock_timestamp(),last_success=clock_timestamp(),
                live_count=cardinality(vids),last_error=null where id=src.id;
        exception when others then
            update notifier.sources set last_attempt=clock_timestamp(),
                last_error=case when sqlstate='P0001' then left(sqlerrm,100) else sqlstate end where id=src.id;
        end;
    end loop;
end $$;
revoke all on all functions in schema notifier from public,anon,authenticated;
revoke all on all tables in schema notifier from public,anon,authenticated;

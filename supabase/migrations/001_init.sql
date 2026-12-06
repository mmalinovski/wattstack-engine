-- ============================================================================
-- WattStack Engine — 001_init.sql
-- Enables pgvector and creates the 5 core tables + similarity dedup RPC.
-- ============================================================================

create extension if not exists "pgcrypto";
create extension if not exists "vector";

-- Custom ENUM types
do $$
begin
    if not exists (select 1 from pg_type where typname = 'signal_region') then
        create type public.signal_region as enum ('US', 'EU');
    end if;
    if not exists (select 1 from pg_type where typname = 'scored_event_status') then
        create type public.scored_event_status as enum ('pending', 'used', 'discarded');
    end if;
    if not exists (select 1 from pg_type where typname = 'issue_status') then
        create type public.issue_status as enum ('draft', 'approved', 'scheduled', 'published');
    end if;
end
$$;

-- 1. raw_signals: primary scraped regulatory, grid queue, and BESS filings
create table if not exists public.raw_signals (
    id uuid primary key default gen_random_uuid(),
    source_name text not null,
    region public.signal_region not null,
    original_language text not null default 'en',
    raw_url text not null unique,
    title text not null,
    raw_text text not null,
    scraped_at timestamptz not null default now(),
    embedding vector(768)
);

create index if not exists idx_raw_signals_region_scraped
    on public.raw_signals (region, scraped_at desc);

create index if not exists idx_raw_signals_source_name
    on public.raw_signals (source_name, scraped_at desc);

create index if not exists idx_raw_signals_embedding_cosine
    on public.raw_signals
    using ivfflat (embedding vector_cosine_ops)
    with (lists = 100);

-- 2. scored_events: triaged, translated, and impact-scored signals
create table if not exists public.scored_events (
    id uuid primary key default gen_random_uuid(),
    raw_signal_id uuid not null references public.raw_signals(id) on delete cascade,
    english_summary text not null,
    impact_score integer not null check (impact_score between 0 and 100),
    category text not null,
    metrics_json jsonb not null default '{}'::jsonb,
    status public.scored_event_status not null default 'pending'
);

create index if not exists idx_scored_events_signal
    on public.scored_events (raw_signal_id);

create index if not exists idx_scored_events_status_impact
    on public.scored_events (status, impact_score desc);

-- 3. entities: persistent knowledge graph of utilities, TSOs, hyperscalers, BESS developers
create table if not exists public.entities (
    id uuid primary key default gen_random_uuid(),
    name text not null unique,
    entity_type text not null,
    region public.signal_region not null,
    notes_history jsonb not null default '[]'::jsonb,
    updated_at timestamptz not null default now()
);

create index if not exists idx_entities_type_region
    on public.entities (entity_type, region);

-- 4. published_issues: newsletters, charts, social posts, QA scores, and Beehiiv IDs
create table if not exists public.published_issues (
    id uuid primary key default gen_random_uuid(),
    publish_date date not null,
    subject_line text not null,
    markdown_body text not null,
    chart_path text,
    social_posts_json jsonb not null default '{}'::jsonb,
    qa_score double precision,
    status public.issue_status not null default 'draft',
    beehiiv_post_id text
);

create index if not exists idx_published_issues_status_date
    on public.published_issues (status, publish_date desc);

-- 5. scraper_runs: fault-isolated execution log for every scraper run
create table if not exists public.scraper_runs (
    id uuid primary key default gen_random_uuid(),
    source_name text not null,
    status text not null check (status in ('running', 'success', 'partial', 'failed')),
    items_fetched integer not null default 0,
    error_message text,
    ran_at timestamptz not null default now()
);

create index if not exists idx_scraper_runs_source_ran_at
    on public.scraper_runs (source_name, ran_at desc);

-- Vector similarity deduplication RPC (cosine similarity > 0.88 by default)
create or replace function public.match_similar_signals(
    query_embedding vector(768),
    similarity_threshold double precision default 0.88,
    match_count integer default 5
)
returns table (
    id uuid,
    source_name text,
    region public.signal_region,
    raw_url text,
    title text,
    scraped_at timestamptz,
    similarity double precision
)
language sql stable
as $$
    select
        rs.id,
        rs.source_name,
        rs.region,
        rs.raw_url,
        rs.title,
        rs.scraped_at,
        1 - (rs.embedding <=> query_embedding) as similarity
    from public.raw_signals rs
    where rs.embedding is not null
      and (1 - (rs.embedding <=> query_embedding)) > similarity_threshold
    order by rs.embedding <=> query_embedding asc
    limit match_count;
$$;

-- ============================================================================
-- CellPass EU (Battery Passport Prototype) — 002_battery_passport.sql
-- Strictly isolated from WattStack tables via the `bp_` prefix so both apps
-- share one Supabase project now and can split cleanly later.
-- ============================================================================

create extension if not exists "pgcrypto";

-- 1. bp_audits: DIN DKE SPEC 99100 gap audits run on prospect/client PDFs
create table if not exists public.bp_audits (
    id uuid primary key default gen_random_uuid(),
    company_name text not null,
    country_code text not null default 'DE',
    model_name text not null,
    battery_category text not null default 'industrial_gt_2kwh'
        check (battery_category in ('industrial_gt_2kwh', 'lmt', 'ev')),
    energy_kwh double precision,
    source_filename text,
    readiness_pct double precision not null default 0,
    verified_count integer not null default 0,
    factory_missing_count integer not null default 0,
    operator_missing_count integer not null default 0,
    total_mandatory_count integer not null default 0,
    fields_json jsonb not null default '{}'::jsonb,
    outreach_email_en text,
    share_token text not null unique,
    supplier_token text not null unique,
    passport_slug text not null unique,
    status text not null default 'audited'
        check (status in ('audited', 'supplier_sent', 'supplier_submitted', 'ready', 'registered')),
    created_by_email text,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create index if not exists idx_bp_audits_created_at
    on public.bp_audits (created_at desc);

create index if not exists idx_bp_audits_company
    on public.bp_audits (company_name);

-- 2. bp_supplier_submissions: immutable timestamped trail of EN/中文 factory inputs
create table if not exists public.bp_supplier_submissions (
    id uuid primary key default gen_random_uuid(),
    audit_id uuid not null references public.bp_audits(id) on delete cascade,
    supplier_company text not null,
    contact_name text not null,
    contact_email text,
    language text not null default 'zh',
    submitted_fields_json jsonb not null default '{}'::jsonb,
    notes text,
    submitted_at timestamptz not null default now()
);

create index if not exists idx_bp_supplier_submissions_audit
    on public.bp_supplier_submissions (audit_id, submitted_at desc);

-- 3. bp_passports: serialized / model-level 3-tier EU Battery Passports + GS1 UPIs
create table if not exists public.bp_passports (
    id uuid primary key default gen_random_uuid(),
    audit_id uuid not null references public.bp_audits(id) on delete cascade,
    passport_slug text not null unique,
    gtin text not null default '04260000000000',
    serial_number text not null,
    gs1_digital_link text not null,
    eu_registry_status text not null default 'draft'
        check (eu_registry_status in ('draft', 'qseal_pending', 'registered')),
    eu_registry_upi text,
    public_payload jsonb not null default '{}'::jsonb,
    legitimate_interest_payload jsonb not null default '{}'::jsonb,
    authorities_payload jsonb not null default '{}'::jsonb,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create index if not exists idx_bp_passports_audit
    on public.bp_passports (audit_id, created_at desc);

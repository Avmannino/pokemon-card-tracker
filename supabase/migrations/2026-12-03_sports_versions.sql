-- Which version of each sports card you have: the base card (variant null)
-- or one found in its sale titles - Desert Shield, Tiffany, O-Pee-Chee,
-- Error / variation, Parallel. Each version has its own raw and graded
-- prices; variant_confirmed is set once you've answered "Which version?".
--
-- Safe to re-run.

alter table public.sports_items
    add column if not exists variant text,
    add column if not exists variant_confirmed boolean not null default false;

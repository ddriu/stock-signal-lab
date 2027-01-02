-- Explicit install: do not touch any previously installed HTTP client's ACLs.
create extension http with schema extensions;
do $$
declare
    proc_name regprocedure;
begin
    for proc_name in
        select p.oid::regprocedure
        from pg_catalog.pg_proc p
        join pg_catalog.pg_depend dep on dep.classid='pg_catalog.pg_proc'::regclass
            and dep.objid=p.oid and dep.deptype='e'
        join pg_catalog.pg_extension e on dep.refclassid='pg_catalog.pg_extension'::regclass
            and e.oid=dep.refobjid and e.extname='http'
    loop
        execute format('revoke execute on function %s from public, anon, authenticated, service_role',proc_name);
    end loop;
end
$$;

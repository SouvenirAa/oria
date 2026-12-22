"""Versioned M3 evidence/facts; registering metadata performs no I/O."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID, JSONB

TABLE_NAMES=('cpu_board_support','product_power_facts','product_installation_facts')
INSTALLATION_PREDICATES=('dimension_limit','slot_sharing','bracket_required','platform_support','ram_support','psu_connections','gpu_psu_advice','transient_requirement','cable_path','power_connectors','independent_cables_required','adapter_required')


def register(metadata):
    if all(n in metadata.tables for n in TABLE_NAMES):
        return {n:metadata.tables[n] for n in ('evidence_records',)+TABLE_NAMES}
    tables={}
    def c(n,t=sa.Text,null=False,default=None):return sa.Column(n,t,nullable=null,server_default=default)
    def uid(n,target=None,null=False):return sa.Column(n,UUID(as_uuid=True),*([sa.ForeignKey(target+'.id',ondelete='RESTRICT')] if target else []),nullable=null)
    def js(n):return c(n,JSONB,default=sa.text("'{}'::jsonb"))
    def ck(s,n):return sa.CheckConstraint(s,name=n)
    def enum(n,values):return ck(n+' IN ('+','.join(repr(x) for x in values)+')',n+'_valid')
    def table(n,*fields):
        t=sa.Table(n,metadata,sa.Column('id',UUID(as_uuid=True),primary_key=True,server_default=sa.text('gen_random_uuid()')),c('created_at',sa.DateTime(timezone=True),default=sa.func.now()),*fields);tables[n]=t;return t
    def dates():return [c('valid_from',sa.DateTime(timezone=True),True),c('valid_to',sa.DateTime(timezone=True),True),ck('valid_to IS NULL OR valid_from IS NULL OR valid_to>valid_from','valid_period')]
    ev=metadata.tables['evidence_records'];tables['evidence_records']=ev
    def provenance():return [uid('source_evidence_id','evidence_records'),c('fact_version'),ck("btrim(fact_version)<>''",'version_required')]
    cpu=table('cpu_board_support',uid('motherboard_id','products'),uid('cpu_id','products'),c('board_revision'),c('cpu_stepping',null=True),c('minimum_bios',null=True),c('support_status'),js('bios_condition'),*provenance(),uid('supersedes_id','cpu_board_support',True),*dates(),enum('support_status',('supported','unsupported','unknown')),ck("btrim(board_revision)<>'' AND jsonb_typeof(bios_condition)='object'",'scope_valid'),sa.UniqueConstraint('motherboard_id','cpu_id','board_revision','fact_version',name='uq_cpu_support_version'))
    power=table('product_power_facts',uid('product_id','products'),c('fact_type'),c('power_mode'),c('value_w',sa.Numeric(12,3)),c('lower_w',sa.Numeric(12,3),True),c('upper_w',sa.Numeric(12,3),True),*provenance(),c('status'),c('assumption_reason',null=True),enum('fact_type',('tdp','amd_ppt','intel_mtp','intel_pl2','board_power','12v_output')),enum('status',('verified','assumed','revoked')),ck("power_mode IN ('stock','eco','pbo','unlocked')",'mode_valid'),ck('value_w>0 AND (lower_w IS NULL OR (lower_w>0 AND lower_w<=value_w)) AND (upper_w IS NULL OR upper_w>=value_w)','power_bounds'),ck("status<>'assumed' OR btrim(coalesce(assumption_reason,''))<>''",'assumption_required'),sa.UniqueConstraint('product_id','fact_type','power_mode','fact_version',name='uq_power_fact_version'))
    install=table('product_installation_facts',uid('product_id','products'),c('predicate'),js('scope'),js('value'),*provenance(),c('status'),enum('predicate',INSTALLATION_PREDICATES),enum('status',('verified','revoked')),ck("jsonb_typeof(scope)='object' AND jsonb_typeof(value)='object' AND value<>'{}'::jsonb",'value_object'),sa.UniqueConstraint('product_id','predicate','fact_version',name='uq_installation_fact_version'))
    for t,cols in ((ev,('source_kind','status')),(ev,('content_sha256',)),(cpu,('motherboard_id','cpu_id','board_revision')),(power,('product_id','power_mode','status')),(install,('product_id','predicate','status'))):sa.Index('ix_m3_'+t.name+'_'+'_'.join(cols),*[t.c[x] for x in cols])
    return tables

GUARD_DDL=["""CREATE FUNCTION m3_fact_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE ev evidence_records; cat text; old_subject uuid;
BEGIN
 IF TG_OP='DELETE' THEN RAISE EXCEPTION 'M3 history cannot be deleted' USING ERRCODE='23514'; END IF;
 IF TG_OP='UPDATE' THEN
  IF TG_TABLE_NAME='evidence_records' THEN
   IF (to_jsonb(NEW)-'status'-'valid_to') IS DISTINCT FROM (to_jsonb(OLD)-'status'-'valid_to') OR NEW.status<>'revoked' THEN RAISE EXCEPTION 'Evidence is immutable except revocation' USING ERRCODE='23514'; END IF;
  ELSIF TG_TABLE_NAME='cpu_board_support' THEN RAISE EXCEPTION 'CPU support history is append only' USING ERRCODE='23514';
  ELSE
   IF (to_jsonb(NEW)-'status') IS DISTINCT FROM (to_jsonb(OLD)-'status') OR NEW.status<>'revoked' THEN RAISE EXCEPTION 'Fact is immutable except revocation' USING ERRCODE='23514'; END IF;
  END IF;
  RETURN NEW;
 END IF;
 IF TG_TABLE_NAME='evidence_records' THEN RETURN NEW; END IF;
 SELECT * INTO ev FROM evidence_records WHERE id=NEW.source_evidence_id;
 IF ev.id IS NULL OR ev.status<>'verified' OR ev.visibility<>'public' THEN RAISE EXCEPTION 'Fact requires verified public evidence' USING ERRCODE='23514'; END IF;
 IF TG_TABLE_NAME='cpu_board_support' THEN
  IF NOT EXISTS(SELECT 1 FROM products WHERE id=NEW.motherboard_id AND category='Motherboard') OR NOT EXISTS(SELECT 1 FROM products WHERE id=NEW.cpu_id AND category='CPU') THEN RAISE EXCEPTION 'Wrong CPU or board category' USING ERRCODE='23514'; END IF;
  IF NEW.supersedes_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM cpu_board_support WHERE id=NEW.supersedes_id AND motherboard_id=NEW.motherboard_id AND cpu_id=NEW.cpu_id AND board_revision=NEW.board_revision) THEN RAISE EXCEPTION 'Superseded subject differs' USING ERRCODE='23514'; END IF;
 ELSIF TG_TABLE_NAME='product_power_facts' THEN
  SELECT category INTO cat FROM products WHERE id=NEW.product_id;
  IF (NEW.fact_type IN ('tdp','amd_ppt','intel_mtp','intel_pl2') AND cat<>'CPU') OR (NEW.fact_type='board_power' AND cat<>'GPU') OR (NEW.fact_type='12v_output' AND cat<>'PSU') THEN RAISE EXCEPTION 'Power fact category differs' USING ERRCODE='23514'; END IF;
 END IF;
 RETURN NEW;
END $$"""]+[f'CREATE TRIGGER m3_{n}_guard BEFORE INSERT OR UPDATE OR DELETE ON {n} FOR EACH ROW EXECUTE FUNCTION m3_fact_guard()' for n in TABLE_NAMES]

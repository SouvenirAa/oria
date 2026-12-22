"""K6 public/offline persistence contract; no database connection on import."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID, JSONB


def register(metadata):
    def col(name, typ=sa.Text, nullable=False, default=None):
        return sa.Column(name, typ, nullable=nullable, server_default=default)
    def fk(name, target, nullable=False):
        return sa.Column(name, UUID(as_uuid=True), sa.ForeignKey(target, ondelete="RESTRICT"), nullable=nullable)
    def js(name, kind="object"):
        return col(name, JSONB, default=sa.text("'{}'::jsonb" if kind=="object" else "'[]'::jsonb"))
    def check(expression, name):return sa.CheckConstraint(expression,name=name)
    def state(name, values, default):
        return [col(name, default=default),check(name+" IN ("+",".join("'"+v+"'" for v in values.split())+")",name+"_valid")]
    def table(name,*fields):
        t=sa.Table(name,metadata,sa.Column("id",UUID(as_uuid=True),primary_key=True,server_default=sa.text("gen_random_uuid()")),
            col("created_at",sa.DateTime(timezone=True),default=sa.func.now()),*fields)
        return t
    def sha(name):return col(name,sa.String(64))
    def alias_fields():
        return [col("language_tag"),col("scope_key"),col("normalizer_version"),
                *state("status","candidate approved rejected revoked","candidate"),js("source_metadata"),
                col("review_note",nullable=True),col("reviewed_at",sa.DateTime(timezone=True),nullable=True),
                col("updated_at",sa.DateTime(timezone=True),default=sa.func.now()),
                check("status <> 'approved' OR (source_metadata <> '{}'::jsonb AND reviewed_at IS NOT NULL)","approval_evidence")]
    tables={}
    tables["catalog_publications"]=table("catalog_publications",col("generation_key",nullable=False),
        *state("state","staging validated active retired failed","staging"),col("mapping_version"),
        col("qualification_policy_version"),sha("manifest_sha256"),js("counts"),col("validation_report_ref",nullable=True),
        col("activated_at",sa.DateTime(timezone=True),nullable=True),sa.UniqueConstraint("generation_key"))
    tables["evidence_records"]=table("evidence_records",col("visibility",default="public"),col("user_id",UUID(as_uuid=True),nullable=True),
        col("source_kind"),col("source_url",nullable=True),fk("source_record_id","source_records.id",True),col("content_ref"),
        sha("content_sha256"),js("locator"),col("source_title",nullable=True),col("source_version",nullable=True),
        col("captured_at",sa.DateTime(timezone=True)),col("valid_from",sa.DateTime(timezone=True),nullable=True),
        col("valid_to",sa.DateTime(timezone=True),nullable=True),*state("status","candidate verified rejected revoked","candidate"),
        col("schema_version"),check("visibility='public' AND user_id IS NULL","public_only"))
    tables["knowledge_documents"]=table("knowledge_documents",col("document_key"),col("version"),col("title"),
        fk("evidence_id","evidence_records.id"),sha("content_sha256"),col("document_kind"),js("applicability"),
        *state("status","draft verified published revoked","draft"),col("primary_language"),js("languages_present","array"),
        col("language_method"),col("language_confidence",sa.Numeric(5,4),True),col("language_review_status"),
        col("language_audit_ref",nullable=True),col("body_status"),
        sa.Column("language_annotation_id",UUID(as_uuid=True),sa.ForeignKey("language_annotations.id",use_alter=True,deferrable=True,initially="DEFERRED",name="fk_documents_language_annotation")),
        sa.UniqueConstraint("document_key","version"),check("language_confidence IS NULL OR language_confidence BETWEEN 0 AND 1","language_confidence_range"))
    tables["knowledge_chunks"]=table("knowledge_chunks",fk("document_id","knowledge_documents.id"),col("chunk_key"),
        col("chunk_index",sa.Integer),col("section_path",nullable=True),col("content"),sha("content_sha256"),
        col("token_count",sa.Integer,True),js("locator"),col("chunker_version"),col("language_tag"),js("languages_present","array"),
        col("language_method"),col("language_review_status"),js("source_regions","array"),
        sa.Column("language_annotation_id",UUID(as_uuid=True),sa.ForeignKey("language_annotations.id",use_alter=True,deferrable=True,initially="DEFERRED",name="fk_chunks_language_annotation")),
        col("embedding_text"),sha("embedding_text_sha256"),col("representation_kind"),js("conditions","array"),
        js("usage_constraints","array"),col("dedup_evidence_id"),col("facts_approved",sa.Boolean,default=sa.false()),
        col("eligible_for_rule_use",sa.Boolean,default=sa.false()),col("eligible_for_online",sa.Boolean,default=sa.false()),
        sa.UniqueConstraint("chunk_key"),sa.UniqueConstraint("document_id","chunk_index"),sa.UniqueConstraint("id","document_id"),
        check("chunk_index>=0 AND (token_count IS NULL OR token_count>=0)","positions_valid"),
        check("NOT facts_approved AND NOT eligible_for_rule_use","no_rule_approval"))
    tables["language_annotations"]=table("language_annotations",fk("document_id","knowledge_documents.id"),
        col("chunk_id",UUID(as_uuid=True),True),col("region_key",nullable=True),col("annotation_target"),sha("target_content_sha256"),
        col("primary_language"),js("languages_present","array"),js("recognizer_identity"),col("confidence",sa.Numeric(5,4),True),
        col("method"),col("review_status"),col("review_evidence_ref",nullable=True),col("annotation_version"),
        sa.ForeignKeyConstraint(["chunk_id","document_id"],["knowledge_chunks.id","knowledge_chunks.document_id"]),
        check("confidence IS NULL OR confidence BETWEEN 0 AND 1","confidence_range"),
        check("(annotation_target='document' AND chunk_id IS NULL AND region_key IS NULL) OR (annotation_target='chunk' AND chunk_id IS NOT NULL AND region_key IS NULL) OR (annotation_target='region' AND region_key IS NOT NULL)","target_shape"))
    tables["chunk_translations"]=table("chunk_translations",fk("source_chunk_id","knowledge_chunks.id"),sha("source_content_sha256"),
        col("target_language"),col("translated_text"),sha("translated_sha256"),js("translation_model_identity"),sha("translation_identity_sha256"),
        col("prompt_version"),col("glossary_version"),js("protected_spans","array"),col("validation_report_ref"),
        *state("status","draft validated rejected revoked","draft"),sa.UniqueConstraint("source_chunk_id","target_language","source_content_sha256","translation_identity_sha256","prompt_version","glossary_version"))
    tables["product_aliases"]=table("product_aliases",fk("product_id","products.id"),col("alias_text"),col("normalized_alias"),col("alias_kind"),
        *alias_fields(),sa.UniqueConstraint("product_id","scope_key","normalized_alias","language_tag","normalizer_version"))
    tables["search_terminology"]=table("search_terminology",col("concept_id",UUID(as_uuid=True)),col("concept_key"),col("concept_kind"),
        col("term_text"),col("normalized_term"),*alias_fields(),
        sa.UniqueConstraint("concept_id","scope_key","normalized_term","language_tag","normalizer_version"),
        check("concept_kind IN ('term','series','chip')","concept_kind_valid"))
    tables["dictionary_releases"]=table("dictionary_releases",col("version"),*state("status","draft validated published revoked","draft"),
        col("manifest_uri"),sha("manifest_sha256"),col("normalizer_version"),sha("source_manifest_sha256"),col("validation_report_uri"),
        col("published_at",sa.DateTime(timezone=True),True),fk("supersedes_id","dictionary_releases.id",True),js("metadata"),sa.UniqueConstraint("version"))
    tables["index_publications"]=table("index_publications",col("index_kind"),col("scope"),fk("catalog_publication_id","catalog_publications.id",True),
        sha("corpus_manifest_sha256"),col("sparse_artifact_key"),col("vector_collection"),col("embedding_model"),col("embedding_dimension",sa.Integer),
        col("template_version"),col("normalization_version"),col("rrf_policy_version"),*state("state","staging validated active retired failed","staging"),
        col("validation_report_ref",nullable=True),col("activated_at",sa.DateTime(timezone=True),True),js("embedding_identity"),
        col("query_policy_version"),col("tokenizer_version"),sha("alias_release_sha256"),col("translation_policy_version"),col("rerank_policy_version"),
        col("language_eval_report_ref"),check("embedding_dimension>0","dimension_positive"),
        check("index_kind IN ('product','knowledge') AND (index_kind <> 'product' OR catalog_publication_id IS NOT NULL)","kind_catalog"),
        check("state NOT IN ('validated','active') OR validation_report_ref IS NOT NULL","validated_report"))
    tables["policy_versions"]=table("policy_versions",col("policy_kind"),col("version"),col("content_ref"),sha("content_sha256"),
        *state("state","draft validated active retired rejected","draft"),col("validation_report_ref",nullable=True),col("approved_by",nullable=True),
        col("activated_at",sa.DateTime(timezone=True),True),sa.UniqueConstraint("policy_kind","version"))
    tables["model_invocations"]=table("model_invocations",col("run_id",UUID(as_uuid=True),True),
        col("attempt_id",UUID(as_uuid=True),True),col("purpose"),col("provider"),col("model"),
        col("provider_request_id",nullable=True),sha("request_hash"),
        *state("state","started succeeded failed cancelled unknown","unknown"),
        col("input_tokens",sa.BigInteger,True),col("output_tokens",sa.BigInteger,True),col("cached_input_tokens",sa.BigInteger,True),
        col("cost_amount",sa.Numeric(24,8),True),col("cost_currency",sa.String(3),True),
        *state("cost_kind","reported estimated unknown","unknown"),col("started_at",sa.DateTime(timezone=True)),
        col("finished_at",sa.DateTime(timezone=True),True),sa.Column("error",JSONB,nullable=True),
        col("call_id",UUID(as_uuid=True)),col("offline_batch_ref"),sha("offline_batch_sha"),col("attempt_index",sa.Integer),
        col("requested_model",nullable=True),col("returned_model",nullable=True),col("cache_write_tokens",sa.BigInteger,True),
        col("usage_source"),col("usage_completeness"),js("known_fields"),js("raw_usage"),js("usage_units"),
        col("pricing_version",nullable=True),col("trace_id",nullable=True),col("span_id",nullable=True),col("environment"),col("project_ref"),
        sa.UniqueConstraint("call_id"),check("run_id IS NULL AND attempt_id IS NULL AND btrim(offline_batch_ref)<>''","offline_only"),
        check("attempt_index>=0 AND (input_tokens IS NULL OR input_tokens>=0) AND (output_tokens IS NULL OR output_tokens>=0) AND (cached_input_tokens IS NULL OR cached_input_tokens>=0) AND (cache_write_tokens IS NULL OR cache_write_tokens>=0)","usage_nonnegative"),
        check("cached_input_tokens IS NULL OR input_tokens IS NULL OR cached_input_tokens<=input_tokens","cached_included"),
        check("purpose IN ('main','summarize','judge','expert','translation','embedding','rerank','ocr')","purpose_valid"),
        check("usage_source IN ('reported','estimated','not_applicable','unknown') AND usage_completeness IN ('complete','partial','unknown','not_applicable')","usage_status_valid"),
        check("(cost_kind='unknown' AND cost_amount IS NULL AND cost_currency IS NULL) OR (cost_kind<>'unknown' AND cost_amount>=0 AND cost_currency ~ '^[A-Z]{3}$')","cost_shape"))
    tables["query_translation_cache"]=table("query_translation_cache",sha("cache_key"),col("owner_scope"),col("visibility",default="public"),
        sha("resolved_query_sha256"),col("source_language"),col("target_language"),sha("protected_input_sha256"),col("translated_query"),
        sha("translated_sha256"),*state("validation_status","validated rejected revoked","rejected"),js("validation_report"),
        sha("translation_identity_sha256"),col("prompt_version"),col("glossary_version"),fk("dictionary_release_id","dictionary_releases.id"),
        col("query_policy_version"),fk("source_invocation_id","model_invocations.id",True),col("expires_at",sa.DateTime(timezone=True),True),
        col("last_used_at",sa.DateTime(timezone=True),True),sa.UniqueConstraint("owner_scope","cache_key"),
        check("visibility='public' AND owner_scope='public'","public_only"))
    tables["rerank_result_cache"]=table("rerank_result_cache",sha("cache_key"),col("owner_scope"),
        *state("status","succeeded rejected revoked","rejected"),sha("query_sha256"),js("ordered_candidates","array"),sha("rerank_identity_sha256"),
        sha("request_parameters_sha256"),sha("publication_fingerprint"),js("scores","array"),col("source_request_seconds",sa.Numeric(18,6),True),
        col("expires_at",sa.DateTime(timezone=True),True),fk("source_invocation_id","model_invocations.id",True),col("raw_response_uri",nullable=True),
        col("raw_response_sha256",sa.String(64),True),sa.UniqueConstraint("owner_scope","cache_key"),check("owner_scope='public'","public_only"),
        check("source_request_seconds IS NULL OR source_request_seconds>=0","seconds_nonnegative"))
    for name in ("index_publications","catalog_publications"):
        tables[name].append_constraint(check("state<>'active' OR (activated_at IS NOT NULL AND validation_report_ref IS NOT NULL)","activation_complete"))
    tables["policy_versions"].append_constraint(check("state<>'active' OR (activated_at IS NOT NULL AND validation_report_ref IS NOT NULL AND approved_by IS NOT NULL)","activation_complete"))
    tables["dictionary_releases"].append_constraint(check("status<>'published' OR published_at IS NOT NULL","publication_complete"))
    aliases=metadata.tables["manufacturer_aliases"]
    for field in [col("alias_kind",default="official_name"),*alias_fields()]:
        if isinstance(field,sa.Column):
            defaults={"language_tag":"und","scope_key":"manufacturer","normalizer_version":"legacy-lower-trim-v1"}
            if field.name in defaults:field.server_default=sa.DefaultClause(defaults[field.name])
        if isinstance(field,sa.Column):aliases.append_column(field)
        else:aliases.append_constraint(field)
    for constraint in list(aliases.constraints):
        if isinstance(constraint,sa.UniqueConstraint) and [c.name for c in constraint.columns]==["alias_key"]:aliases.constraints.remove(constraint)
    aliases.c.alias_key.unique=False
    aliases.append_constraint(sa.UniqueConstraint("manufacturer_id","scope_key","alias_key","language_tag","normalizer_version",name="uq_manufacturer_aliases_scoped"))
    for name,t in tables.items():
        for c in t.columns:
            if c.name.endswith("sha256") or c.name in ("cache_key","publication_fingerprint","request_hash","offline_batch_sha"):
                t.append_constraint(check(f"{c.name} IS NULL OR {c.name} ~ '^[0-9a-f]{{64}}$'",c.name+"_sha"))
            if isinstance(c.type,JSONB) and c.name != "error":
                kind="array" if c.name in ("languages_present","conditions","usage_constraints","source_regions","protected_spans","ordered_candidates","scores") else "object"
                t.append_constraint(check(f"jsonb_typeof({c.name})='{kind}'",c.name+"_shape"))
        for key in ("document_id","content_sha256","source_chunk_id","status","state"):
            if key in t.c:sa.Index("ix_"+name+"_"+key,t.c[key])
    for name,key in (("product_aliases","normalized_alias"),("search_terminology","normalized_term")):
        sa.Index("ix_"+name+"_lookup",tables[name].c[key],tables[name].c.status)
    sa.Index("ix_manufacturer_aliases_lookup",aliases.c.alias_key,aliases.c.status)
    sa.Index("uq_index_publications_active",tables["index_publications"].c.index_kind,tables["index_publications"].c.scope,unique=True,
             postgresql_where=sa.text("state='active'"))
    sa.Index("uq_policy_versions_active",tables["policy_versions"].c.policy_kind,unique=True,postgresql_where=sa.text("state='active'"))
    sa.Index("uq_catalog_publications_active",sa.literal_column("(true)"),unique=True,
             postgresql_where=sa.text("state='active'"))._set_parent(tables["catalog_publications"])
    a=tables["language_annotations"]
    sa.Index("uq_language_annotations_identity",a.c.document_id,a.c.annotation_target,
             sa.func.coalesce(a.c.chunk_id,sa.text("'00000000-0000-0000-0000-000000000000'::uuid")),
             sa.func.coalesce(a.c.region_key,""),a.c.annotation_version,unique=True)
    sa.Index("ix_model_invocations_offline",tables["model_invocations"].c.offline_batch_ref,tables["model_invocations"].c.started_at)
    return tables

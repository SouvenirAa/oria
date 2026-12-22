"""Finite trusted artifact registry for explicit ordinary plan adoption."""
from decimal import Decimal
import sqlalchemy as sa
from app.domain.agent_contracts import ToolResult
from app.domain.state_contracts import StateError,canonical_hash
from app.application.agents.read_tools import (CatalogData,ProductData,EvidenceData,PriceData,
    BenchmarkData,BuildData,CompareData)
from app.infrastructure.persistence.run_state import one


ARTIFACTS={
    'evidence_report':{'evidence_read':EvidenceData},
    'product_candidates':{'catalog_search':CatalogData,'product_read':ProductData},
    'prices':{'price_read':PriceData},'benchmark':{'benchmark_read':BenchmarkData},
    'configuration':{'build_read':BuildData},'version_compare':{'build_compare':CompareData}}


async def validate_plan_artifact(c,t,ctx,step,execution):
    revision=await one(c,sa.select(t['execution_plan_revisions']).where(t['execution_plan_revisions'].c.id==step['plan_revision_id']))
    definition=next(x for x in revision['steps'] if x['step_key']==step['step_key'])
    kind=definition['expected_artifact_kind'];model=ARTIFACTS.get(kind,{}).get(execution['tool_name'])
    if model is None:raise StateError('PLAN_ARTIFACT_INVALID','步骤产物类型与准确工具不一致')
    output=ToolResult.model_validate(execution['output_projection'])
    if output.status!='ok' or output.requirement_revision_id!=ctx.requirement_revision_id or execution['contract_version']!='1':
        raise StateError('PLAN_ARTIFACT_INVALID','工具产物修订或合同不再适用')
    data=model.model_validate(output.data);refs=[]
    def require(ok):
        if not ok:raise StateError('PLAN_ARTIFACT_INVALID','准确产物身份、来源或当前有效性未通过复核')
    async def product(pid,revision=None):
        row=await one(c,sa.select(t['products']).where(t['products'].c.id==pid))
        require(row and row['status']=='catalogued' and (revision is None or row['spec_revision']==revision))
        refs.append({'product_id':str(pid),'spec_revision':row['spec_revision']});return row
    async def build(value):
        row=await one(c,sa.select(t['build_versions']).where(t['build_versions'].c.id==value.version_id,
            t['build_versions'].c.user_id==ctx.user_id,t['build_versions'].c.build_id==value.build_id,
            t['build_versions'].c.requirement_revision_id==value.requirement_revision_id))
        require(row and value.requirement_revision_id==ctx.requirement_revision_id)
        require(row['new_purchase_total_minor']==value.new_purchase_total_minor and row['currency']==value.currency)
        refs.append({'version_id':str(value.version_id),'input_hash':row['input_hash']})
    if kind=='evidence_report':
        chunk,doc,evidence=t['knowledge_chunks'],t['knowledge_documents'],t['evidence_records']
        row=await one(c,sa.select(chunk.c.id,chunk.c.content_sha256,evidence.c.content_sha256.label('source_sha'))
            .join(doc,chunk.c.document_id==doc.c.id).join(evidence,doc.c.evidence_id==evidence.c.id)
            .where(chunk.c.id==data.evidence_id,chunk.c.eligible_for_online==True,
                doc.c.status=='published',evidence.c.status=='verified'))
        require(row and row['source_sha']==data.content_sha256)
        refs.append({'chunk_id':str(data.evidence_id),'chunk_sha256':row['content_sha256'],
            'source_sha256':data.content_sha256,'conditions_sha256':canonical_hash(data.conditions)})
    elif kind=='product_candidates':
        require(bool(data.products))
        for item in data.products:await product(item.product_id,item.spec_revision)
    elif kind=='prices':
        require(bool(data.prices))
        for item in data.prices:
            await product(item.product_id);require(item.amount_minor is not None and item.selected_record_id is not None)
            record=None
            for name,amount in (('product_reference_prices','reference_price_minor'),('product_price_estimates','amount_minor')):
                table=t[name]
                record=await one(c,sa.select(table).where(table.c.id==item.selected_record_id,table.c.product_id==item.product_id))
                if record:
                    require(record[amount]==item.amount_minor and record['currency']==item.currency);break
            if record is None:
                obs,offer=t['price_observations'],t['offers']
                record=await one(c,sa.select(obs).join(offer,obs.c.offer_id==offer.c.id).where(
                    obs.c.id==item.selected_record_id,offer.c.product_id==item.product_id,
                    offer.c.match_status=='verified',offer.c.status=='active'))
                require(record and record['current_price_minor']==item.amount_minor and record['currency']==item.currency)
            refs.append({'price_record_id':str(item.selected_record_id),'amount_minor':item.amount_minor,'currency':item.currency})
    elif kind=='benchmark':
        require(bool(data.benchmarks))
        for item in data.benchmarks:
            current=await product(item.product_id);metrics=([item.primary] if item.primary else [])+item.display_metrics
            require(bool(metrics))
            for metric in metrics:
                value=t['benchmark_values'];matches=t['benchmark_target_matches']
                row=await one(c,sa.select(value).join(matches,matches.c.value_id==value.c.id).where(
                    value.c.id==metric.value_id,matches.c.target_id==current['benchmark_target_id'],
                    matches.c.match_status=='confirmed',value.c.validation_status=='passed',value.c.value_status=='valid'))
                require(row and metric.value is not None and Decimal(row['value'])==metric.value)
                refs.append({'benchmark_value_id':str(metric.value_id),'metric_id':str(row['metric_id'])})
    elif kind=='configuration':await build(data)
    elif kind=='version_compare':
        await build(data.left);await build(data.right)
        require(data.left.build_id==data.build_id==data.right.build_id)
    return {'accepted':True,'manifest':{'artifact_kind':kind,'source_tool_execution_id':str(execution['id']),
        'source_tool_name':execution['tool_name'],'output_sha256':canonical_hash(execution['output_projection']),
        'references':refs,'fact_approval':False}}

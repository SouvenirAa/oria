"""Unified M0--M6 P1 state contracts, frozen DDL from verified 0010 clone."""
from alembic import op
import sqlalchemy as sa
revision='20261104_0011'
down_revision='20261101_0010'
branch_labels=None
depends_on=None
TABLE_NAMES=('automation_definitions', 'automation_occurrences', 'automation_reports', 'automation_revisions', 'dependency_call_permits', 'dependency_circuits', 'execution_plan_revisions', 'execution_plans', 'expert_dispatches', 'expert_profile_revisions', 'expert_profiles', 'governance_audit_events', 'model_call_reservations', 'model_cost_authorizations', 'notifications', 'plan_step_executions', 'role_assignments', 'run_skill_bindings', 'scheduler_owners', 'scheduler_pools', 'skill_publications', 'skill_revisions', 'skills', 'user_preference_events', 'user_preference_revisions')
UP_SQL=['ALTER TABLE conversations ADD COLUMN first_message_id UUID',
 'ALTER TABLE conversations ADD COLUMN first_client_message_id TEXT',
 "ALTER TABLE conversations ADD COLUMN title_source TEXT DEFAULT 'fallback' NOT NULL",
 "ALTER TABLE conversations ADD COLUMN title_status TEXT DEFAULT 'fallback' NOT NULL",
 "ALTER TABLE conversations ADD COLUMN title_revision BIGINT DEFAULT '1' NOT NULL",
 'ALTER TABLE conversations ADD COLUMN title_source_message_id UUID',
 'ALTER TABLE conversations ADD COLUMN title_generation_operation_id UUID',
 'ALTER TABLE conversations ADD COLUMN title_input_hash VARCHAR(64)',
 'ALTER TABLE model_invocations DROP CONSTRAINT "ck_model_invocations_online_offline_exclusive"',
 'ALTER TABLE model_invocations DROP CONSTRAINT "ck_model_invocations_purpose_valid"',
 'ALTER TABLE model_invocations ADD COLUMN context_kind TEXT',
 'ALTER TABLE model_invocations ADD COLUMN operation_id UUID',
 'ALTER TABLE model_invocations ADD COLUMN reservation_id UUID',
 "ALTER TABLE operations ADD COLUMN scope_kind TEXT DEFAULT 'task' NOT NULL",
 'ALTER TABLE operations ADD COLUMN conversation_id UUID',
 'ALTER TABLE operations ADD COLUMN source_message_id UUID',
 "ALTER TABLE operations ADD COLUMN actor_type TEXT DEFAULT 'human' NOT NULL",
 'ALTER TABLE operations ADD COLUMN actor_ref UUID',
 "ALTER TABLE operations ADD COLUMN effect_policy TEXT DEFAULT 'apply_current' NOT NULL",
 'ALTER TABLE runs ADD COLUMN root_run_id UUID',
 'ALTER TABLE runs ADD COLUMN resume_from_run_id UUID',
 'ALTER TABLE runs ADD COLUMN resume_checkpoint_ref JSONB',
 'ALTER TABLE runs ADD COLUMN continuation_reason TEXT',
 'ALTER TABLE runs ADD COLUMN pool_id UUID',
 "ALTER TABLE runs ADD COLUMN workload_class TEXT DEFAULT 'heavy' NOT NULL",
 "ALTER TABLE runs ADD COLUMN scheduler_state TEXT DEFAULT 'none' NOT NULL",
 'ALTER TABLE runs ADD COLUMN arrival_seq BIGINT',
 'ALTER TABLE runs ADD COLUMN first_queued_at TIMESTAMP WITH TIME ZONE',
 'ALTER TABLE runs ADD COLUMN queue_entered_at TIMESTAMP WITH TIME ZONE',
 "ALTER TABLE runs ADD COLUMN queue_wait_ms BIGINT DEFAULT '0' NOT NULL",
 'ALTER TABLE runs ADD COLUMN queue_deadline_at TIMESTAMP WITH TIME ZONE',
 "ALTER TABLE runs ADD COLUMN slot_epoch BIGINT DEFAULT '0' NOT NULL",
 'ALTER TABLE runs ADD COLUMN slot_expires_at TIMESTAMP WITH TIME ZONE',
 "ALTER TABLE runs ADD COLUMN run_kind TEXT DEFAULT 'coordinator' NOT NULL",
 "ALTER TABLE runs ADD COLUMN expert_depth INTEGER DEFAULT '0' NOT NULL",
 "ALTER TABLE runs ADD COLUMN expert_family_accepted_count INTEGER DEFAULT '0' NOT NULL",
 'ALTER TABLE user_preferences DROP CONSTRAINT "ck_user_preferences_state_valid"',
 'ALTER TABLE user_preferences DROP CONSTRAINT "uq_m2_user_preferences_user_id_preference_key"',
 'ALTER TABLE user_preferences ALTER COLUMN preference_key DROP NOT NULL',
 "ALTER TABLE user_preferences ALTER COLUMN schema_version SET DEFAULT 'preference-v2'",
 'ALTER TABLE user_preferences ADD COLUMN current_revision_id UUID',
 "ALTER TABLE users ADD COLUMN preference_profile_revision BIGINT DEFAULT '0' NOT NULL",
 '\n'
 'CREATE TABLE automation_definitions (\n'
 '\tid UUID NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tuser_id UUID NOT NULL, \n'
 '\tconversation_id UUID, \n'
 '\ttask_id UUID, \n'
 '\tname TEXT NOT NULL, \n'
 "\tstate TEXT DEFAULT 'draft' NOT NULL, \n"
 '\tstate_reason TEXT, \n'
 '\tcurrent_revision_id UUID, \n'
 "\tcost_period_policy JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 "\tcontrol_epoch BIGINT DEFAULT '1' NOT NULL, \n"
 "\trow_version BIGINT DEFAULT '1' NOT NULL, \n"
 '\tnext_scheduled_for_at TIMESTAMP WITH TIME ZONE, \n'
 '\tevaluated_through_at TIMESTAMP WITH TIME ZONE, \n'
 '\tactive_occurrence_id UUID, \n'
 '\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tdeleted_at TIMESTAMP WITH TIME ZONE, \n'
 '\tCONSTRAINT pk_automation_definitions PRIMARY KEY (id), \n'
 '\tCONSTRAINT ck_automation_definitions_state_enum CHECK (state IN '
 "('draft','enabled','paused','needs_action','completed','deleted')), \n"
 '\tCONSTRAINT uq_personal_automation_definitions_id_user_id UNIQUE (id, user_id), \n'
 '\tCONSTRAINT uq_personal_automation_definitions_id_user_id_conversation_id UNIQUE (id, user_id, '
 'conversation_id), \n'
 '\tCONSTRAINT ck_automation_definitions_versions_positive CHECK (control_epoch>0 AND row_version>0)\n'
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE automation_occurrences (\n'
 '\tid UUID NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tdefinition_id UUID NOT NULL, \n'
 '\tuser_id UUID NOT NULL, \n'
 '\tscheduled_for TIMESTAMP WITH TIME ZONE NOT NULL, \n'
 '\trevision_id UUID NOT NULL, \n'
 '\taccepted_control_epoch BIGINT NOT NULL, \n'
 '\tconsent_event_id UUID NOT NULL, \n'
 '\ttrigger_kind TEXT NOT NULL, \n'
 '\tlocal_schedule_label TEXT NOT NULL, \n'
 '\tfold SMALLINT, \n'
 '\toperation_id UUID NOT NULL, \n'
 '\trun_id UUID, \n'
 '\tstate TEXT NOT NULL, \n'
 '\treason_code TEXT, \n'
 "\tinput_manifest JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 '\tinput_sha256 VARCHAR(64) NOT NULL, \n'
 '\taccepted_at TIMESTAMP WITH TIME ZONE NOT NULL, \n'
 '\tdeadline_at TIMESTAMP WITH TIME ZONE NOT NULL, \n'
 '\tfinished_at TIMESTAMP WITH TIME ZONE, \n'
 '\treport_id UUID, \n'
 "\terror_detail JSONB DEFAULT '{}'::jsonb, \n"
 '\tCONSTRAINT pk_automation_occurrences PRIMARY KEY (id), \n'
 '\tCONSTRAINT ck_automation_occurrences_state_enum CHECK (state IN '
 "('queued','running','succeeded','no_change','skipped','blocked','failed','cancelled')), \n"
 '\tCONSTRAINT ck_automation_occurrences_input_sha256_sha CHECK (input_sha256 IS NULL OR input_sha256 ~ '
 "'^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT uq_personal_automation_occurrences_definition_id_scheduled_for UNIQUE (definition_id, '
 'scheduled_for), \n'
 '\tCONSTRAINT uq_personal_automation_occurrences_id_definition_id_user_id UNIQUE (id, definition_id, '
 'user_id), \n'
 '\tCONSTRAINT uq_personal_automation_occurrences_operation_id UNIQUE (operation_id), \n'
 '\tCONSTRAINT uq_personal_automation_occurrences_run_id UNIQUE (run_id), \n'
 "\tCONSTRAINT ck_automation_occurrences_terminal_time CHECK (state IN ('queued','running') OR finished_at "
 'IS NOT NULL)\n'
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE automation_reports (\n'
 '\tid UUID NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\toccurrence_id UUID NOT NULL, \n'
 '\tdefinition_id UUID NOT NULL, \n'
 '\tuser_id UUID NOT NULL, \n'
 '\tresult_kind TEXT NOT NULL, \n'
 '\tpublic_summary TEXT NOT NULL, \n'
 "\tresult_payload JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 '\tcandidate_build_version_id UUID, \n'
 '\tbaseline_report_id UUID, \n'
 "\tevidence_manifest JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 '\treport_sha256 VARCHAR(64) NOT NULL, \n'
 '\tgenerated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n'
 "\toutdated_at_commit BOOLEAN DEFAULT 'false' NOT NULL, \n"
 '\tretained_until TIMESTAMP WITH TIME ZONE, \n'
 '\tCONSTRAINT pk_automation_reports PRIMARY KEY (id), \n'
 '\tCONSTRAINT ck_automation_reports_result_kind_enum CHECK (result_kind IN '
 "('changed','no_change','reminder','blocked','failed','skipped','cancelled')), \n"
 '\tCONSTRAINT ck_automation_reports_report_sha256_sha CHECK (report_sha256 IS NULL OR report_sha256 ~ '
 "'^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT uq_personal_automation_reports_occurrence_id UNIQUE (occurrence_id), \n'
 '\tCONSTRAINT uq_personal_automation_reports_id_definition_id_user_id UNIQUE (id, definition_id, user_id)\n'
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE automation_revisions (\n'
 '\tid UUID NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tdefinition_id UUID NOT NULL, \n'
 '\tuser_id UUID NOT NULL, \n'
 '\trevision_number INTEGER NOT NULL, \n'
 '\tparent_revision_id UUID, \n'
 '\tschema_version TEXT NOT NULL, \n'
 '\tintent_kind TEXT NOT NULL, \n'
 '\tinstructions TEXT NOT NULL, \n'
 '\ttarget_mode TEXT NOT NULL, \n'
 "\ttarget_refs JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 '\tfixed_requirement_revision_id UUID, \n'
 '\tfixed_build_version_id UUID, \n'
 '\tskill_id UUID, \n'
 '\tskill_revision_id UUID, \n'
 '\tskill_publication_id UUID, \n'
 '\tskill_content_sha256 VARCHAR(64), \n'
 '\tschedule_kind TEXT NOT NULL, \n'
 '\ttimezone TEXT NOT NULL, \n'
 '\ttzdb_version TEXT NOT NULL, \n'
 '\tonce_at TIMESTAMP WITH TIME ZONE, \n'
 '\tlocal_time TIME WITHOUT TIME ZONE, \n'
 "\tweekdays SMALLINT[] DEFAULT '{}'::smallint[] NOT NULL, \n"
 '\tstarts_at TIMESTAMP WITH TIME ZONE NOT NULL, \n'
 '\tends_at TIMESTAMP WITH TIME ZONE NOT NULL, \n'
 '\teffective_from_at TIMESTAMP WITH TIME ZONE NOT NULL, \n'
 '\tdst_gap_policy TEXT NOT NULL, \n'
 '\tdst_fold_policy TEXT NOT NULL, \n'
 '\tmisfire_policy TEXT NOT NULL, \n'
 '\tcatchup_window_seconds INTEGER NOT NULL, \n'
 '\tmax_catchup_count SMALLINT NOT NULL, \n'
 '\texecution_timeout_seconds INTEGER NOT NULL, \n'
 '\tmax_attempts SMALLINT NOT NULL, \n'
 '\tretry_policy_version TEXT NOT NULL, \n'
 "\tnotification_policy JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 "\tprice_rule JSONB DEFAULT '{}'::jsonb, \n"
 "\tpermission_binding JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 '\tconsent_event_id UUID, \n'
 '\tmodel_cost_authorization_id UUID, \n'
 '\tsingle_execution_cost_limit NUMERIC(24, 8) NOT NULL, \n'
 '\tperiod_cost_limit NUMERIC(24, 8) NOT NULL, \n'
 '\tlifetime_cost_limit NUMERIC(24, 8) NOT NULL, \n'
 '\tcost_currency VARCHAR(3) NOT NULL, \n'
 '\tinput_sha256 VARCHAR(64) NOT NULL, \n'
 '\tcreated_by_operation_id UUID NOT NULL, \n'
 "\tpayload JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 '\tCONSTRAINT pk_automation_revisions PRIMARY KEY (id), \n'
 '\tCONSTRAINT ck_automation_revisions_skill_content_sha256_sha CHECK (skill_content_sha256 IS NULL OR '
 "skill_content_sha256 ~ '^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT ck_automation_revisions_input_sha256_sha CHECK (input_sha256 IS NULL OR input_sha256 ~ '
 "'^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT uq_personal_automation_revisions_definition_id_revision_number UNIQUE (definition_id, '
 'revision_number), \n'
 '\tCONSTRAINT uq_personal_automation_revisions_id_definition_id_user_id UNIQUE (id, definition_id, '
 'user_id), \n'
 '\tCONSTRAINT ck_automation_revisions_bounds CHECK (revision_number>0 AND ends_at>starts_at AND '
 'execution_timeout_seconds BETWEEN 1 AND 90 AND max_attempts BETWEEN 1 AND 3), \n'
 "\tCONSTRAINT ck_automation_revisions_schedule_policy CHECK (dst_gap_policy='skip' AND "
 "dst_fold_policy='earlier_only' AND max_catchup_count IN (0,1) AND catchup_window_seconds BETWEEN 0 AND "
 '86400), \n'
 "\tCONSTRAINT ck_automation_revisions_schedule_shape CHECK ((schedule_kind='once' AND once_at IS NOT NULL "
 'AND local_time IS NULL AND cardinality(weekdays)=0 AND once_at>=starts_at AND once_at<ends_at) OR '
 "(schedule_kind='daily' AND once_at IS NULL AND local_time IS NOT NULL AND cardinality(weekdays)=0) OR "
 "(schedule_kind='weekly' AND once_at IS NULL AND local_time IS NOT NULL AND cardinality(weekdays)>0 AND "
 'weekdays <@ ARRAY[1,2,3,4,5,6,7]::smallint[])), \n'
 '\tCONSTRAINT ck_automation_revisions_cost_bounds CHECK (single_execution_cost_limit>=0 AND '
 'period_cost_limit>=single_execution_cost_limit AND lifetime_cost_limit>=period_cost_limit)\n'
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE dependency_call_permits (\n'
 '\tid UUID DEFAULT gen_random_uuid() NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tcircuit_id UUID NOT NULL, \n'
 '\tcall_id UUID NOT NULL, \n'
 '\tcircuit_epoch BIGINT NOT NULL, \n'
 '\tpermit_kind TEXT NOT NULL, \n'
 "\tstate TEXT DEFAULT 'admitted' NOT NULL, \n"
 "\trow_version INTEGER DEFAULT '0' NOT NULL, \n"
 '\tcontext_kind TEXT NOT NULL, \n'
 '\trun_id UUID, \n'
 '\tattempt_id UUID, \n'
 '\tonline_operation_id UUID, \n'
 '\trouting_decision_id UUID, \n'
 '\tparent_turn_id UUID, \n'
 '\toffline_batch_ref TEXT, \n'
 '\toffline_batch_sha VARCHAR(64), \n'
 '\ttool_execution_id UUID, \n'
 '\tmodel_invocation_id UUID, \n'
 '\treservation_id UUID, \n'
 '\tlogical_request_key TEXT NOT NULL, \n'
 '\tphysical_attempt_index INTEGER NOT NULL, \n'
 '\trequest_hash VARCHAR(64) NOT NULL, \n'
 '\taccepted_run_fence BIGINT, \n'
 '\taccepted_slot_epoch BIGINT, \n'
 '\towner_instance TEXT NOT NULL, \n'
 '\tadmitted_at TIMESTAMP WITH TIME ZONE NOT NULL, \n'
 '\texpires_at TIMESTAMP WITH TIME ZONE NOT NULL, \n'
 '\tsending_at TIMESTAMP WITH TIME ZONE, \n'
 '\tfinished_at TIMESTAMP WITH TIME ZONE, \n'
 '\toutcome_class TEXT, \n'
 '\toutcome_code TEXT, \n'
 '\tprovider_request_id TEXT, \n'
 '\tcompletion_hash VARCHAR(64), \n'
 '\tapplied_to_circuit BOOLEAN DEFAULT false NOT NULL, \n'
 '\tCONSTRAINT pk_dependency_call_permits PRIMARY KEY (id), \n'
 "\tCONSTRAINT ck_dependency_call_permits_permit_kind_valid CHECK (permit_kind IN ('regular','probe')), \n"
 '\tCONSTRAINT ck_dependency_call_permits_state_valid CHECK (state IN '
 "('admitted','sending','completed','expired','cancelled','not_sent')), \n"
 '\tCONSTRAINT uq_rg_dependency_call_permits_call_id UNIQUE (call_id), \n'
 '\tCONSTRAINT ck_dependency_call_permits_attempt_bounded CHECK (physical_attempt_index BETWEEN 0 AND 2), \n'
 '\tCONSTRAINT uq_rg_permit_circuit_id UNIQUE (circuit_id, id), \n'
 "\tCONSTRAINT ck_dependency_call_permits_permit_context CHECK ((context_kind='run' AND run_id IS NOT NULL "
 'AND attempt_id IS NOT NULL AND online_operation_id IS NULL AND offline_batch_ref IS NULL) OR '
 "(context_kind='online_operation' AND online_operation_id IS NOT NULL AND run_id IS NULL AND attempt_id IS "
 "NULL AND offline_batch_ref IS NULL) OR (context_kind='conversation_turn' AND routing_decision_id IS NOT "
 'NULL AND parent_turn_id=routing_decision_id AND run_id IS NULL AND attempt_id IS NULL AND '
 "offline_batch_ref IS NULL) OR (context_kind='offline_batch' AND run_id IS NULL AND attempt_id IS NULL AND "
 'offline_batch_ref IS NOT NULL AND offline_batch_sha IS NOT NULL)), \n'
 '\tCONSTRAINT ck_dependency_call_permits_rg_offline_batch_sha_sha CHECK (offline_batch_sha IS NULL OR '
 "offline_batch_sha ~ '^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT ck_dependency_call_permits_rg_request_hash_sha CHECK (request_hash IS NULL OR request_hash ~ '
 "'^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT ck_dependency_call_permits_rg_completion_hash_sha CHECK (completion_hash IS NULL OR '
 "completion_hash ~ '^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT ck_dependency_call_permits_permit_lease_closure CHECK (expires_at>admitted_at AND '
 "(context_kind<>'run' OR (accepted_run_fence IS NOT NULL AND accepted_slot_epoch IS NOT NULL)))\n"
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE dependency_circuits (\n'
 '\tid UUID DEFAULT gen_random_uuid() NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tscope_key TEXT NOT NULL, \n'
 '\tenvironment TEXT NOT NULL, \n'
 '\tdependency_kind TEXT NOT NULL, \n'
 '\tprovider_profile_ref TEXT NOT NULL, \n'
 '\tprovider_profile_sha256 VARCHAR(64) NOT NULL, \n'
 '\toperation_key TEXT NOT NULL, \n'
 '\tresource_key TEXT NOT NULL, \n'
 '\tpolicy_version_id UUID NOT NULL, \n'
 "\tstate TEXT DEFAULT 'closed' NOT NULL, \n"
 "\tepoch BIGINT DEFAULT '0' NOT NULL, \n"
 "\trow_version BIGINT DEFAULT '0' NOT NULL, \n"
 "\teligible_failure_streak INTEGER DEFAULT '0' NOT NULL, \n"
 "\trecovery_failure_count INTEGER DEFAULT '0' NOT NULL, \n"
 "\tcooldown_seconds INTEGER DEFAULT '60' NOT NULL, \n"
 '\topened_at TIMESTAMP WITH TIME ZONE, \n'
 '\tretry_at TIMESTAMP WITH TIME ZONE, \n'
 '\trate_limited_until TIMESTAMP WITH TIME ZONE, \n'
 "\tconfig_state TEXT DEFAULT 'enabled' NOT NULL, \n"
 '\tdisabled_at TIMESTAMP WITH TIME ZONE, \n'
 '\tdisabled_reason TEXT, \n'
 '\tprobe_permit_id UUID, \n'
 '\tlast_transition_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tlast_outcome_code TEXT, \n'
 '\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tCONSTRAINT pk_dependency_circuits PRIMARY KEY (id), \n'
 "\tCONSTRAINT ck_dependency_circuits_state_valid CHECK (state IN ('closed','open','half_open')), \n"
 '\tCONSTRAINT ck_dependency_circuits_config_state_valid CHECK (config_state IN '
 "('enabled','disabled_auth','disabled_manual')), \n"
 '\tCONSTRAINT uq_rg_dependency_circuits_scope_key UNIQUE (scope_key), \n'
 '\tCONSTRAINT ck_dependency_circuits_counters_valid CHECK (epoch>=0 AND eligible_failure_streak>=0 AND '
 'cooldown_seconds BETWEEN 60 AND 300), \n'
 '\tCONSTRAINT ck_dependency_circuits_rg_provider_profile_sha256_sha CHECK (provider_profile_sha256 IS NULL '
 "OR provider_profile_sha256 ~ '^[0-9a-f]{64}$'), \n"
 "\tCONSTRAINT ck_dependency_circuits_circuit_closure CHECK ((state='half_open')=(probe_permit_id IS NOT "
 "NULL) AND (state<>'open' OR retry_at IS NOT NULL))\n"
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE execution_plan_revisions (\n'
 '\tid UUID DEFAULT gen_random_uuid() NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tplan_id UUID NOT NULL, \n'
 '\tuser_id UUID NOT NULL, \n'
 '\trevision_number INTEGER NOT NULL, \n'
 '\tparent_revision_id UUID, \n'
 '\tsource_operation_id UUID NOT NULL, \n'
 "\tschema_version TEXT DEFAULT 'execution-plan-v1' NOT NULL, \n"
 '\tgoal TEXT NOT NULL, \n'
 '\tchange_reason TEXT NOT NULL, \n'
 '\trequirement_revision_id UUID NOT NULL, \n'
 '\tinput_manifest_sha256 VARCHAR(64) NOT NULL, \n'
 "\tsteps JSONB DEFAULT '[]'::jsonb NOT NULL, \n"
 "\tcoverage_manifest JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 '\tcontent_sha256 VARCHAR(64) NOT NULL, \n'
 '\tCONSTRAINT pk_execution_plan_revisions PRIMARY KEY (id), \n'
 '\tCONSTRAINT uq_rg_execution_plan_revisions_plan_id_revision_number UNIQUE (plan_id, revision_number), \n'
 '\tCONSTRAINT uq_rg_execution_plan_revisions_plan_id_id UNIQUE (plan_id, id), \n'
 '\tCONSTRAINT ck_execution_plan_revisions_revision_positive CHECK (revision_number>0), \n'
 "\tCONSTRAINT ck_execution_plan_revisions_steps_bounded CHECK (jsonb_typeof(steps)='array' AND "
 'jsonb_array_length(steps) BETWEEN 1 AND 12), \n'
 '\tCONSTRAINT uq_rg_revision_owner UNIQUE (id, user_id), \n'
 '\tCONSTRAINT ck_execution_plan_revisions_rg_input_manifest_sha256_sha CHECK (input_manifest_sha256 IS NULL '
 "OR input_manifest_sha256 ~ '^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT ck_execution_plan_revisions_rg_content_sha256_sha CHECK (content_sha256 IS NULL OR '
 "content_sha256 ~ '^[0-9a-f]{64}$')\n"
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE execution_plans (\n'
 '\tid UUID DEFAULT gen_random_uuid() NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tuser_id UUID NOT NULL, \n'
 '\tconversation_id UUID NOT NULL, \n'
 '\ttask_id UUID, \n'
 '\tcoordinator_run_id UUID NOT NULL, \n'
 '\trequirement_revision_id UUID NOT NULL, \n'
 '\tcurrent_revision_id UUID, \n'
 "\tlock_version INTEGER DEFAULT '0' NOT NULL, \n"
 "\tstate TEXT DEFAULT 'active' NOT NULL, \n"
 '\treason_code TEXT, \n'
 '\tsource_plan_id UUID, \n'
 '\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tCONSTRAINT pk_execution_plans PRIMARY KEY (id), \n'
 '\tCONSTRAINT ck_execution_plans_state_valid CHECK (state IN '
 "('active','waiting_user','blocked','completed','failed','cancelled','superseded')), \n"
 '\tCONSTRAINT uq_rg_execution_plans_coordinator_run_id UNIQUE (coordinator_run_id), \n'
 '\tCONSTRAINT uq_rg_execution_plans_id_user_id UNIQUE (id, user_id)\n'
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE expert_dispatches (\n'
 '\tid UUID DEFAULT gen_random_uuid() NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tuser_id UUID NOT NULL, \n'
 '\tcoordinator_run_id UUID NOT NULL, \n'
 '\tplan_step_execution_id UUID NOT NULL, \n'
 '\tprofile_id UUID NOT NULL, \n'
 '\tprofile_revision_id UUID NOT NULL, \n'
 '\tprofile_sha256 VARCHAR(64) NOT NULL, \n'
 '\tchild_operation_id UUID NOT NULL, \n'
 '\tchild_run_id UUID NOT NULL, \n'
 '\tdispatch_request_key TEXT NOT NULL, \n'
 "\tinput_manifest JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 '\tinput_sha256 VARCHAR(64) NOT NULL, \n'
 '\taccepted_parent_fence BIGINT NOT NULL, \n'
 '\taccepted_plan_version INTEGER NOT NULL, \n'
 '\tmodel_cost_authorization_id UUID, \n'
 '\texecution_scope_key TEXT NOT NULL, \n'
 '\taccepted_at TIMESTAMP WITH TIME ZONE NOT NULL, \n'
 '\tdeadline_at TIMESTAMP WITH TIME ZONE NOT NULL, \n'
 '\tslot_released_at TIMESTAMP WITH TIME ZONE, \n'
 '\ttrace_link_ref TEXT, \n'
 "\toutput_contract_version TEXT DEFAULT 'expert-result-v1' NOT NULL, \n"
 '\tCONSTRAINT pk_expert_dispatches PRIMARY KEY (id), \n'
 '\tCONSTRAINT uq_rg_expert_dispatches_plan_step_execution_id UNIQUE (plan_step_execution_id), \n'
 '\tCONSTRAINT uq_rg_expert_dispatches_child_operation_id UNIQUE (child_operation_id), \n'
 '\tCONSTRAINT uq_rg_expert_dispatches_child_run_id UNIQUE (child_run_id), \n'
 '\tCONSTRAINT uq_rg_expert_dispatches_coordinator_run_id_dispatch_request_key UNIQUE (coordinator_run_id, '
 'dispatch_request_key), \n'
 '\tCONSTRAINT ck_expert_dispatches_rg_profile_sha256_sha CHECK (profile_sha256 IS NULL OR profile_sha256 ~ '
 "'^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT ck_expert_dispatches_rg_input_sha256_sha CHECK (input_sha256 IS NULL OR input_sha256 ~ '
 "'^[0-9a-f]{64}$')\n"
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE expert_profile_revisions (\n'
 '\tid UUID DEFAULT gen_random_uuid() NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tprofile_id UUID NOT NULL, \n'
 '\trevision_number INTEGER NOT NULL, \n'
 "\tschema_version TEXT DEFAULT 'expert-profile-v1' NOT NULL, \n"
 '\tdisplay_name TEXT NOT NULL, \n'
 '\tresponsibility TEXT NOT NULL, \n'
 '\tsystem_prompt_ref TEXT NOT NULL, \n'
 '\tsystem_prompt_sha256 VARCHAR(64) NOT NULL, \n'
 '\tmodel_profile_ref TEXT NOT NULL, \n'
 '\tmodel_profile_sha256 VARCHAR(64) NOT NULL, \n'
 '\tdomain_keys TEXT[] NOT NULL, \n'
 '\tcapability_keys TEXT[] NOT NULL, \n'
 '\ttool_allowlist TEXT[] NOT NULL, \n'
 '\tinput_schema_ref TEXT NOT NULL, \n'
 '\toutput_schema_ref TEXT NOT NULL, \n'
 '\tcontract_sha256 VARCHAR(64) NOT NULL, \n'
 "\tlimits JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 '\tcontext_policy_ref TEXT NOT NULL, \n'
 '\trelease_manifest_ref TEXT NOT NULL, \n'
 '\trelease_manifest_sha256 VARCHAR(64) NOT NULL, \n'
 "\tpublication_state TEXT DEFAULT 'validated' NOT NULL, \n"
 "\tstate_version INTEGER DEFAULT '0' NOT NULL, \n"
 '\tpublished_at TIMESTAMP WITH TIME ZONE, \n'
 '\twithdrawn_at TIMESTAMP WITH TIME ZONE, \n'
 '\tCONSTRAINT pk_expert_profile_revisions PRIMARY KEY (id), \n'
 '\tCONSTRAINT ck_expert_profile_revisions_publication_state_valid CHECK (publication_state IN '
 "('validated','published','withdrawn','blocked')), \n"
 '\tCONSTRAINT uq_rg_expert_profile_revisions_profile_id_revision_number UNIQUE (profile_id, '
 'revision_number), \n'
 '\tCONSTRAINT uq_rg_expert_profile_revisions_profile_id_id UNIQUE (profile_id, id), \n'
 '\tCONSTRAINT ck_expert_profile_revisions_revision_positive CHECK (revision_number>0 AND '
 'state_version>=0), \n'
 '\tCONSTRAINT ck_expert_profile_revisions_rg_system_prompt_sha256_sha CHECK (system_prompt_sha256 IS NULL '
 "OR system_prompt_sha256 ~ '^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT ck_expert_profile_revisions_rg_model_profile_sha256_sha CHECK (model_profile_sha256 IS NULL '
 "OR model_profile_sha256 ~ '^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT ck_expert_profile_revisions_rg_contract_sha256_sha CHECK (contract_sha256 IS NULL OR '
 "contract_sha256 ~ '^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT ck_expert_profile_revisions_rg_release_manifest_sha256_sha CHECK (release_manifest_sha256 IS '
 "NULL OR release_manifest_sha256 ~ '^[0-9a-f]{64}$')\n"
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE expert_profiles (\n'
 '\tid UUID DEFAULT gen_random_uuid() NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tprofile_key TEXT NOT NULL, \n'
 "\tstate TEXT DEFAULT 'paused' NOT NULL, \n"
 "\tlock_version INTEGER DEFAULT '0' NOT NULL, \n"
 '\tpublished_revision_id UUID, \n'
 '\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tCONSTRAINT pk_expert_profiles PRIMARY KEY (id), \n'
 "\tCONSTRAINT ck_expert_profiles_state_valid CHECK (state IN ('active','paused','blocked','retired')), \n"
 '\tCONSTRAINT uq_rg_expert_profiles_profile_key UNIQUE (profile_key), \n'
 "\tCONSTRAINT ck_expert_profiles_active_profile_published CHECK (state<>'active' OR published_revision_id "
 'IS NOT NULL)\n'
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE governance_audit_events (\n'
 '\tid UUID NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tactor_kind TEXT NOT NULL, \n'
 '\tactor_user_id UUID, \n'
 '\tservice_principal TEXT, \n'
 '\tactor_key TEXT NOT NULL, \n'
 '\towner_user_id UUID, \n'
 '\taction TEXT NOT NULL, \n'
 '\tsubject_type TEXT NOT NULL, \n'
 '\tsubject_id UUID NOT NULL, \n'
 '\tsnapshot_sha256 VARCHAR(64), \n'
 '\tpermission_registry_version TEXT NOT NULL, \n'
 '\texpected_subject_version BIGINT, \n'
 '\tbefore_version BIGINT, \n'
 '\tafter_version BIGINT, \n'
 '\tcase_id UUID, \n'
 '\tcase_version BIGINT, \n'
 '\toutcome TEXT NOT NULL, \n'
 '\treason_code TEXT, \n'
 '\trequest_id TEXT NOT NULL, \n'
 '\tidempotency_key TEXT NOT NULL, \n'
 '\trequest_sha256 VARCHAR(64) NOT NULL, \n'
 "\tpayload JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 '\tCONSTRAINT pk_governance_audit_events PRIMARY KEY (id), \n'
 '\tCONSTRAINT ck_governance_audit_events_actor_kind_enum CHECK (actor_kind IN '
 "('user','service','bootstrap')), \n"
 '\tCONSTRAINT ck_governance_audit_events_snapshot_sha256_sha CHECK (snapshot_sha256 IS NULL OR '
 "snapshot_sha256 ~ '^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT ck_governance_audit_events_outcome_enum CHECK (outcome IN '
 "('applied','denied','conflict','noop')), \n"
 '\tCONSTRAINT ck_governance_audit_events_request_sha256_sha CHECK (request_sha256 IS NULL OR request_sha256 '
 "~ '^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT uq_personal_governance_audit_events_actor_key_acti_d19bb4dedeac UNIQUE (actor_key, action, '
 'idempotency_key), \n'
 "\tCONSTRAINT ck_governance_audit_events_actor_shape CHECK ((actor_kind='user' AND actor_user_id IS NOT "
 "NULL AND service_principal IS NULL) OR (actor_kind IN ('service','bootstrap') AND actor_user_id IS NULL "
 'AND service_principal IS NOT NULL)), \n'
 '\tCONSTRAINT ck_governance_audit_events_case_shape CHECK ((case_id IS NULL AND case_version IS NULL) OR '
 '(case_id IS NOT NULL AND case_version>0))\n'
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE model_call_reservations (\n'
 '\tid UUID DEFAULT gen_random_uuid() NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tcall_id UUID NOT NULL, \n'
 '\tauthorization_id UUID NOT NULL, \n'
 '\tuser_id UUID NOT NULL, \n'
 '\tcontext_kind TEXT NOT NULL, \n'
 '\toperation_id UUID, \n'
 '\trun_id UUID, \n'
 '\tattempt_id UUID, \n'
 '\trouting_decision_id UUID, \n'
 '\tparent_turn_id UUID, \n'
 '\tautomation_definition_id UUID, \n'
 '\tautomation_occurrence_id UUID, \n'
 '\trequest_hash VARCHAR(64) NOT NULL, \n'
 '\tpurpose TEXT NOT NULL, \n'
 '\tprovider_profile_sha256 VARCHAR(64) NOT NULL, \n'
 '\treserved_amount NUMERIC(24, 8) NOT NULL, \n'
 '\tcurrency VARCHAR(3) NOT NULL, \n'
 '\tperiod_start_at TIMESTAMP WITH TIME ZONE NOT NULL, \n'
 '\tperiod_end_at TIMESTAMP WITH TIME ZONE NOT NULL, \n'
 '\tperiod_policy_sha256 VARCHAR(64) NOT NULL, \n'
 "\tstate TEXT DEFAULT 'reserved' NOT NULL, \n"
 '\treserved_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tdispatch_started_at TIMESTAMP WITH TIME ZONE, \n'
 '\tsettled_at TIMESTAMP WITH TIME ZONE, \n'
 '\tinvocation_id UUID, \n'
 "\tsettlement_version INTEGER DEFAULT '0' NOT NULL, \n"
 '\toutcome_evidence_ref TEXT, \n'
 '\texecution_scope_key TEXT NOT NULL, \n'
 "\tcontext_payload JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 '\tCONSTRAINT pk_model_call_reservations PRIMARY KEY (id), \n'
 '\tCONSTRAINT ck_model_call_reservations_state_valid CHECK (state IN '
 "('reserved','dispatched','unknown','settled','released_not_sent')), \n"
 '\tCONSTRAINT uq_rg_model_call_reservations_call_id UNIQUE (call_id), \n'
 '\tCONSTRAINT ck_model_call_reservations_amount_nonnegative CHECK (reserved_amount>=0 AND '
 'settlement_version>=0), \n'
 '\tCONSTRAINT ck_model_call_reservations_context_valid CHECK (context_kind IN '
 "('run','conversation_turn','online_operation','offline_batch')), \n"
 '\tCONSTRAINT ck_model_call_reservations_rg_request_hash_sha CHECK (request_hash IS NULL OR request_hash ~ '
 "'^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT ck_model_call_reservations_rg_provider_profile_sha256_sha CHECK (provider_profile_sha256 IS '
 "NULL OR provider_profile_sha256 ~ '^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT ck_model_call_reservations_rg_period_policy_sha256_sha CHECK (period_policy_sha256 IS NULL OR '
 "period_policy_sha256 ~ '^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT ck_model_call_reservations_reservation_dispatch_closure CHECK ((state IN '
 "('reserved','released_not_sent') AND invocation_id IS NULL) OR (state IN "
 "('dispatched','unknown','settled') AND invocation_id IS NOT NULL))\n"
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE model_cost_authorizations (\n'
 '\tid UUID DEFAULT gen_random_uuid() NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tuser_id UUID NOT NULL, \n'
 '\tauthorization_version INTEGER NOT NULL, \n'
 '\tsupersedes_id UUID, \n'
 '\tapproval_event_id UUID NOT NULL, \n'
 "\tstate TEXT DEFAULT 'active' NOT NULL, \n"
 '\tclosed_at TIMESTAMP WITH TIME ZONE, \n'
 '\trevocation_reason TEXT, \n'
 "\tauthorized_payload JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 '\tauthorized_payload_sha256 VARCHAR(64) NOT NULL, \n'
 '\tautomation_definition_id UUID, \n'
 '\tvalid_from TIMESTAMP WITH TIME ZONE NOT NULL, \n'
 '\texpires_at TIMESTAMP WITH TIME ZONE NOT NULL, \n'
 "\tcurrency VARCHAR(3) DEFAULT 'CNY' NOT NULL, \n"
 '\tsingle_execution_limit NUMERIC(24, 8) NOT NULL, \n'
 '\tperiod_limit NUMERIC(24, 8) NOT NULL, \n'
 '\tlifetime_limit NUMERIC(24, 8) NOT NULL, \n'
 '\tperiod_kind TEXT NOT NULL, \n'
 '\tperiod_timezone TEXT NOT NULL, \n'
 '\tperiod_policy_sha256 VARCHAR(64) NOT NULL, \n'
 '\tCONSTRAINT pk_model_cost_authorizations PRIMARY KEY (id), \n'
 '\tCONSTRAINT ck_model_cost_authorizations_state_valid CHECK (state IN '
 "('active','closed','revoked','expired')), \n"
 '\tCONSTRAINT ck_model_cost_authorizations_limits_nonnegative CHECK (single_execution_limit>=0 AND '
 'period_limit>=0 AND lifetime_limit>=0), \n'
 '\tCONSTRAINT ck_model_cost_authorizations_period_valid CHECK (period_kind IN '
 "('calendar_day','calendar_week','calendar_month')), \n"
 '\tCONSTRAINT ck_model_cost_authorizations_valid_interval CHECK (valid_from<expires_at), \n'
 '\tCONSTRAINT uq_rg_grant_owner UNIQUE (id, user_id), \n'
 '\tCONSTRAINT ck_model_cost_authorizations_rg_authorized_payload_sha256_sha CHECK '
 "(authorized_payload_sha256 IS NULL OR authorized_payload_sha256 ~ '^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT ck_model_cost_authorizations_rg_period_policy_sha256_sha CHECK (period_policy_sha256 IS NULL '
 "OR period_policy_sha256 ~ '^[0-9a-f]{64}$')\n"
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE notifications (\n'
 '\tid UUID NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tuser_id UUID NOT NULL, \n'
 '\tdefinition_id UUID, \n'
 '\toccurrence_id UUID, \n'
 '\treport_id UUID, \n'
 '\tkind TEXT NOT NULL, \n'
 '\tdedup_key TEXT NOT NULL, \n'
 "\tpayload JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 "\tstate TEXT DEFAULT 'pending' NOT NULL, \n"
 '\tdelivered_at TIMESTAMP WITH TIME ZONE, \n'
 '\tread_at TIMESTAMP WITH TIME ZONE, \n'
 '\tsuppressed_reason TEXT, \n'
 '\tCONSTRAINT pk_notifications PRIMARY KEY (id), \n'
 "\tCONSTRAINT ck_notifications_state_enum CHECK (state IN ('pending','available','read','suppressed')), \n"
 '\tCONSTRAINT uq_personal_notifications_user_id_dedup_key UNIQUE (user_id, dedup_key)\n'
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE plan_step_executions (\n'
 '\tid UUID DEFAULT gen_random_uuid() NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tplan_id UUID NOT NULL, \n'
 '\tplan_revision_id UUID NOT NULL, \n'
 '\tstep_key TEXT NOT NULL, \n'
 '\tuser_id UUID NOT NULL, \n'
 '\tcoordinator_run_id UUID NOT NULL, \n'
 "\tstate TEXT DEFAULT 'pending' NOT NULL, \n"
 "\tadoption_state TEXT DEFAULT 'not_applicable' NOT NULL, \n"
 "\trow_version INTEGER DEFAULT '0' NOT NULL, \n"
 '\tsource_tool_execution_id UUID, \n'
 '\tchild_run_id UUID, \n'
 '\tinput_manifest_sha256 VARCHAR(64) NOT NULL, \n'
 "\tresult_manifest JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 '\tresult_sha256 VARCHAR(64), \n'
 '\treused_from_step_execution_id UUID, \n'
 "\tvalidation_results JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 '\treason_code TEXT, \n'
 '\tstarted_at TIMESTAMP WITH TIME ZONE, \n'
 '\tfinished_at TIMESTAMP WITH TIME ZONE, \n'
 '\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tCONSTRAINT pk_plan_step_executions PRIMARY KEY (id), \n'
 '\tCONSTRAINT ck_plan_step_executions_state_valid CHECK (state IN '
 "('pending','running','result_ready','blocked','failed','cancelled','skipped')), \n"
 '\tCONSTRAINT ck_plan_step_executions_adoption_state_valid CHECK (adoption_state IN '
 "('not_applicable','pending','accepted','rejected','stale')), \n"
 '\tCONSTRAINT uq_rg_plan_step_executions_coordinator_run_id_pla_0ba2ad9a961a UNIQUE (coordinator_run_id, '
 'plan_revision_id, step_key), \n'
 '\tCONSTRAINT ck_plan_step_executions_rg_input_manifest_sha256_sha CHECK (input_manifest_sha256 IS NULL OR '
 "input_manifest_sha256 ~ '^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT ck_plan_step_executions_rg_result_sha256_sha CHECK (result_sha256 IS NULL OR result_sha256 ~ '
 "'^[0-9a-f]{64}$'), \n"
 "\tCONSTRAINT ck_plan_step_executions_adoption_requires_result CHECK (adoption_state<>'accepted' OR "
 "state='result_ready')\n"
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE role_assignments (\n'
 '\tid UUID NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tuser_id UUID NOT NULL, \n'
 '\trole_key TEXT NOT NULL, \n'
 '\tpermission_registry_version TEXT NOT NULL, \n'
 '\tgranted_by_user_id UUID, \n'
 '\tgrant_event_id UUID NOT NULL, \n'
 '\tgranted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\texpires_at TIMESTAMP WITH TIME ZONE, \n'
 '\trevoked_at TIMESTAMP WITH TIME ZONE, \n'
 '\trevoked_by_user_id UUID, \n'
 '\trevoke_event_id UUID, \n'
 "\tversion BIGINT DEFAULT '1' NOT NULL, \n"
 '\tCONSTRAINT pk_role_assignments PRIMARY KEY (id), \n'
 '\tCONSTRAINT uq_personal_role_assignments_grant_event_id UNIQUE (grant_event_id), \n'
 '\tCONSTRAINT uq_personal_role_assignments_revoke_event_id UNIQUE (revoke_event_id), \n'
 '\tCONSTRAINT ck_role_assignments_no_self_grant CHECK (granted_by_user_id IS NULL OR '
 'granted_by_user_id<>user_id), \n'
 '\tCONSTRAINT ck_role_assignments_expiry_valid CHECK (expires_at IS NULL OR expires_at>granted_at), \n'
 '\tCONSTRAINT ck_role_assignments_version_positive CHECK (version>0), \n'
 '\tCONSTRAINT ck_role_assignments_revocation_shape CHECK ((revoked_at IS NULL AND revoked_by_user_id IS '
 'NULL AND revoke_event_id IS NULL) OR (revoked_at>=granted_at AND revoked_by_user_id IS NOT NULL AND '
 'revoke_event_id IS NOT NULL))\n'
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE run_skill_bindings (\n'
 '\tid UUID NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\trun_id UUID NOT NULL, \n'
 '\tuser_id UUID NOT NULL, \n'
 '\tskill_id UUID NOT NULL, \n'
 '\trevision_id UUID NOT NULL, \n'
 '\tpublication_id UUID, \n'
 '\tselection_origin TEXT NOT NULL, \n'
 '\tcontent_sha256 VARCHAR(64) NOT NULL, \n'
 '\tapplicability_fingerprint VARCHAR(64) NOT NULL, \n'
 '\tpolicy_version TEXT NOT NULL, \n'
 "\tbinding_epoch INTEGER DEFAULT '1' NOT NULL, \n"
 "\tload_state TEXT DEFAULT 'selected' NOT NULL, \n"
 '\tselected_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tlast_checked_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tloaded_at TIMESTAMP WITH TIME ZONE, \n'
 '\treason_code TEXT NOT NULL, \n'
 '\tsource_message_id UUID, \n'
 "\tmetadata JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 '\tCONSTRAINT pk_run_skill_bindings PRIMARY KEY (id), \n'
 '\tCONSTRAINT ck_run_skill_bindings_content_sha256_sha CHECK (content_sha256 IS NULL OR content_sha256 ~ '
 "'^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT ck_run_skill_bindings_applicability_fingerprint_sha CHECK (applicability_fingerprint IS NULL '
 "OR applicability_fingerprint ~ '^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT ck_run_skill_bindings_load_state_enum CHECK (load_state IN '
 "('selected','loaded','skipped','blocked')), \n"
 '\tCONSTRAINT uq_personal_run_skill_bindings_run_id_binding_epoch_skill_id UNIQUE (run_id, binding_epoch, '
 'skill_id), \n'
 '\tCONSTRAINT ck_run_skill_bindings_epoch_positive CHECK (binding_epoch>0)\n'
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE scheduler_owners (\n'
 '\tid UUID DEFAULT gen_random_uuid() NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tpool_id UUID NOT NULL, \n'
 '\tuser_id UUID NOT NULL, \n'
 "\tlast_served_ticket BIGINT DEFAULT '0' NOT NULL, \n"
 '\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tCONSTRAINT pk_scheduler_owners PRIMARY KEY (id), \n'
 '\tCONSTRAINT uq_rg_scheduler_owners_pool_id_user_id UNIQUE (pool_id, user_id)\n'
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE scheduler_pools (\n'
 '\tid UUID DEFAULT gen_random_uuid() NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tenvironment_key TEXT NOT NULL, \n'
 '\tpool_key TEXT NOT NULL, \n'
 "\tstate TEXT DEFAULT 'enabled' NOT NULL, \n"
 '\tpolicy_version_id UUID NOT NULL, \n'
 '\tmax_active INTEGER NOT NULL, \n'
 "\tmax_waiting INTEGER DEFAULT '100' NOT NULL, \n"
 "\tmax_waiting_per_owner INTEGER DEFAULT '10' NOT NULL, \n"
 "\tmax_active_per_owner INTEGER DEFAULT '2' NOT NULL, \n"
 "\tmax_parked INTEGER DEFAULT '100' NOT NULL, \n"
 "\tmax_parked_per_owner INTEGER DEFAULT '10' NOT NULL, \n"
 "\tmax_queue_wait_ms INTEGER DEFAULT '30000' NOT NULL, \n"
 "\taging_after_ms INTEGER DEFAULT '60000' NOT NULL, \n"
 "\tnext_arrival_seq BIGINT DEFAULT '1' NOT NULL, \n"
 "\tservice_ticket BIGINT DEFAULT '0' NOT NULL, \n"
 "\tclass_cursor INTEGER DEFAULT '0' NOT NULL, \n"
 "\tlock_version INTEGER DEFAULT '0' NOT NULL, \n"
 '\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tCONSTRAINT pk_scheduler_pools PRIMARY KEY (id), \n'
 "\tCONSTRAINT ck_scheduler_pools_state_valid CHECK (state IN ('enabled','draining','disabled')), \n"
 '\tCONSTRAINT uq_rg_scheduler_pools_environment_key_pool_key UNIQUE (environment_key, pool_key), \n'
 '\tCONSTRAINT ck_scheduler_pools_capacity_positive CHECK (max_active>0 AND max_waiting>0 AND '
 'max_waiting_per_owner>0), \n'
 '\tCONSTRAINT ck_scheduler_pools_counters_valid CHECK (class_cursor BETWEEN 0 AND 3 AND next_arrival_seq>0 '
 'AND service_ticket>=0)\n'
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE skill_publications (\n'
 '\tid UUID NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tskill_id UUID NOT NULL, \n'
 '\trevision_id UUID NOT NULL, \n'
 '\tchannel TEXT NOT NULL, \n'
 '\tpublication_number INTEGER NOT NULL, \n'
 "\tsnapshot JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 '\tsnapshot_sha256 VARCHAR(64) NOT NULL, \n'
 '\tsource_revision_sha256 VARCHAR(64) NOT NULL, \n'
 "\tstate TEXT DEFAULT 'submitted' NOT NULL, \n"
 "\tis_current BOOLEAN DEFAULT 'false' NOT NULL, \n"
 '\tsubmitted_by_user_id UUID NOT NULL, \n'
 '\tsubmitted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\treview_event_id UUID, \n'
 "\tevaluation_manifest JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 "\tlock_version BIGINT DEFAULT '1' NOT NULL, \n"
 '\tpublished_at TIMESTAMP WITH TIME ZONE, \n'
 '\twithdrawn_at TIMESTAMP WITH TIME ZONE, \n'
 '\tblocked_at TIMESTAMP WITH TIME ZONE, \n'
 '\twithdrawal_reason_code TEXT, \n'
 '\tblock_reason_code TEXT, \n'
 '\tsupersedes_publication_id UUID, \n'
 '\tCONSTRAINT pk_skill_publications PRIMARY KEY (id), \n'
 "\tCONSTRAINT ck_skill_publications_channel_enum CHECK (channel IN ('platform','community')), \n"
 '\tCONSTRAINT ck_skill_publications_snapshot_sha256_sha CHECK (snapshot_sha256 IS NULL OR snapshot_sha256 ~ '
 "'^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT ck_skill_publications_source_revision_sha256_sha CHECK (source_revision_sha256 IS NULL OR '
 "source_revision_sha256 ~ '^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT ck_skill_publications_state_enum CHECK (state IN '
 "('submitted','approved','published','rejected','withdrawn','blocked')), \n"
 '\tCONSTRAINT uq_personal_skill_publications_skill_id_channel_pu_b8cb753eb353 UNIQUE (skill_id, channel, '
 'publication_number), \n'
 "\tCONSTRAINT ck_skill_publications_current_published CHECK (NOT is_current OR state='published'), \n"
 '\tCONSTRAINT ck_skill_publications_version_positive CHECK (publication_number>0 AND lock_version>0), \n'
 "\tCONSTRAINT ck_skill_publications_approval_required CHECK (state NOT IN ('approved','published') OR "
 'review_event_id IS NOT NULL)\n'
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE skill_revisions (\n'
 '\tid UUID NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tskill_id UUID NOT NULL, \n'
 '\trevision_number INTEGER NOT NULL, \n'
 '\tschema_version TEXT NOT NULL, \n'
 '\ttitle TEXT, \n'
 '\tsummary TEXT, \n'
 '\tbody_markdown TEXT, \n'
 "\tdomain_keys TEXT[] DEFAULT '{}'::text[] NOT NULL, \n"
 "\tcapability_keys TEXT[] DEFAULT '{}'::text[] NOT NULL, \n"
 "\ttags TEXT[] DEFAULT '{}'::text[] NOT NULL, \n"
 "\tkeywords TEXT[] DEFAULT '{}'::text[] NOT NULL, \n"
 "\tapplicability JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 "\tevidence_requirements JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 "\tstop_conditions JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 '\tsource_kind TEXT NOT NULL, \n'
 "\tsource_refs JSONB DEFAULT '[]'::jsonb NOT NULL, \n"
 '\tsource_publication_id UUID, \n'
 '\tcopied_from_revision_id UUID, \n'
 '\tcontent_sha256 VARCHAR(64) NOT NULL, \n'
 '\tinput_hash VARCHAR(64) NOT NULL, \n'
 '\tcreated_by_user_id UUID NOT NULL, \n'
 '\tsource_operation_id UUID NOT NULL, \n'
 '\tredacted_at TIMESTAMP WITH TIME ZONE, \n'
 '\tCONSTRAINT pk_skill_revisions PRIMARY KEY (id), \n'
 '\tCONSTRAINT ck_skill_revisions_content_sha256_sha CHECK (content_sha256 IS NULL OR content_sha256 ~ '
 "'^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT ck_skill_revisions_input_hash_sha CHECK (input_hash IS NULL OR input_hash ~ '
 "'^[0-9a-f]{64}$'), \n"
 '\tCONSTRAINT uq_personal_skill_revisions_skill_id_id UNIQUE (skill_id, id), \n'
 '\tCONSTRAINT uq_personal_skill_revisions_skill_id_revision_number UNIQUE (skill_id, revision_number), \n'
 '\tCONSTRAINT ck_skill_revisions_revision_positive CHECK (revision_number>0), \n'
 '\tCONSTRAINT ck_skill_revisions_content_present CHECK (redacted_at IS NOT NULL OR (title IS NOT NULL AND '
 'summary IS NOT NULL AND body_markdown IS NOT NULL AND cardinality(domain_keys)>0 AND '
 'cardinality(capability_keys)>0)), \n'
 '\tCONSTRAINT ck_skill_revisions_source_kind_valid CHECK (source_kind IN '
 "('manual','conversation_extract','publication_copy','platform_authored'))\n"
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE skills (\n'
 '\tid UUID NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\towner_kind TEXT NOT NULL, \n'
 '\towner_user_id UUID, \n'
 '\tcreated_by_user_id UUID NOT NULL, \n'
 "\tstate TEXT DEFAULT 'draft' NOT NULL, \n"
 '\tlatest_revision_id UUID, \n'
 '\tactive_revision_id UUID, \n'
 "\tlock_version BIGINT DEFAULT '1' NOT NULL, \n"
 '\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tdeleted_at TIMESTAMP WITH TIME ZONE, \n'
 '\tCONSTRAINT pk_skills PRIMARY KEY (id), \n'
 "\tCONSTRAINT ck_skills_owner_kind_enum CHECK (owner_kind IN ('user','platform')), \n"
 "\tCONSTRAINT ck_skills_state_enum CHECK (state IN ('draft','active','paused','blocked','deleted')), \n"
 "\tCONSTRAINT ck_skills_owner_shape CHECK ((owner_kind='user' AND owner_user_id IS NOT NULL) OR "
 "(owner_kind='platform' AND owner_user_id IS NULL)), \n"
 "\tCONSTRAINT ck_skills_control_valid CHECK (lock_version>0 AND (state<>'deleted' OR deleted_at IS NOT "
 'NULL))\n'
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE user_preference_events (\n'
 '\tid UUID NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tuser_id UUID NOT NULL, \n'
 '\tpreference_id UUID NOT NULL, \n'
 '\tevent_type TEXT NOT NULL, \n'
 '\tprevious_revision_id UUID, \n'
 '\tnew_revision_id UUID, \n'
 '\toperation_id UUID, \n'
 '\tsource_message_id UUID, \n'
 '\tsource_hash VARCHAR(64) NOT NULL, \n'
 '\toccurred_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tCONSTRAINT pk_user_preference_events PRIMARY KEY (id), \n'
 '\tCONSTRAINT ck_user_preference_events_identity_preference_event_kind CHECK (event_type IN '
 "('create','update','pause','resume','revoke','delete','resolve_conflict'))\n"
 ')\n'
 '\n',
 '\n'
 'CREATE TABLE user_preference_revisions (\n'
 '\tid UUID NOT NULL, \n'
 '\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n'
 '\tpreference_id UUID NOT NULL, \n'
 '\tuser_id UUID NOT NULL, \n'
 '\trevision_number INTEGER NOT NULL, \n'
 "\tschema_version TEXT DEFAULT 'preference-fact-v1' NOT NULL, \n"
 '\tsource_text TEXT, \n'
 '\tstatement TEXT, \n'
 '\tsource_kind TEXT NOT NULL, \n'
 '\tsource_message_id UUID, \n'
 '\tsource_operation_id UUID, \n'
 '\tsource_language TEXT NOT NULL, \n'
 '\tscope_kind TEXT NOT NULL, \n'
 '\tdomain_key TEXT, \n'
 '\ttarget_categories JSONB, \n'
 "\tapplicability JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 '\tpolarity TEXT NOT NULL, \n'
 '\tstrength TEXT NOT NULL, \n'
 '\tnormalized_conditions JSONB, \n'
 '\tnormalization_version TEXT NOT NULL, \n'
 "\tparser_identity JSONB DEFAULT '{}'::jsonb NOT NULL, \n"
 '\texception_of_preference_id UUID, \n'
 '\texception_of_revision_id UUID, \n'
 '\tredacted_at TIMESTAMP WITH TIME ZONE, \n'
 '\tCONSTRAINT pk_user_preference_revisions PRIMARY KEY (id), \n'
 '\tCONSTRAINT uq_identity_preference_number UNIQUE (preference_id, revision_number), \n'
 '\tCONSTRAINT uq_identity_revision_owner UNIQUE (preference_id, id, user_id), \n'
 '\tCONSTRAINT ck_user_preference_revisions_identity_fact_enums CHECK (revision_number>0 AND scope_kind IN '
 "('global','domain') AND polarity IN ('like','avoid') AND strength IN ('soft','required')), \n"
 "\tCONSTRAINT ck_user_preference_revisions_identity_fact_scope CHECK ((scope_kind='global' AND domain_key "
 "IS NULL) OR (scope_kind='domain' AND domain_key IS NOT NULL)), \n"
 '\tCONSTRAINT ck_user_preference_revisions_identity_fact_source CHECK (source_message_id IS NOT NULL OR '
 'source_operation_id IS NOT NULL), \n'
 '\tCONSTRAINT ck_user_preference_revisions_identity_target_categories CHECK (target_categories IS NULL OR '
 "(jsonb_typeof(target_categories)='array' AND jsonb_array_length(target_categories)>0)), \n"
 '\tCONSTRAINT ck_user_preference_revisions_identity_redaction CHECK ((redacted_at IS NULL AND source_text '
 'IS NOT NULL AND statement IS NOT NULL) OR (redacted_at IS NOT NULL AND source_text IS NULL AND statement '
 'IS NULL AND normalized_conditions IS NULL))\n'
 ')\n'
 '\n',
 'ALTER TABLE conversations ADD CONSTRAINT ck_conversations_identity_title_state CHECK (title_source IN '
 "('fallback','model','user') AND title_status IN ('fallback','pending','ready') AND title_revision>0)",
 'ALTER TABLE conversations ADD CONSTRAINT uq_identity_first_send UNIQUE (user_id, first_client_message_id)',
 'ALTER TABLE model_invocations ADD CONSTRAINT ck_model_invocations_rg_invocation_context CHECK ((\n'
 " (context_kind='run' AND run_id IS NOT NULL AND attempt_id IS NOT NULL AND routing_decision_id IS NULL AND "
 'operation_id IS NULL AND offline_batch_ref IS NULL AND offline_batch_sha IS NULL)\n'
 " OR (context_kind='conversation_turn' AND run_id IS NULL AND attempt_id IS NULL AND operation_id IS NULL "
 'AND routing_decision_id IS NOT NULL AND parent_turn_id=routing_decision_id AND user_id IS NOT NULL AND '
 'conversation_id IS NOT NULL AND offline_batch_ref IS NULL AND offline_batch_sha IS NULL)\n'
 " OR (context_kind='online_operation' AND run_id IS NULL AND attempt_id IS NULL AND routing_decision_id IS "
 'NULL AND operation_id IS NOT NULL AND user_id IS NOT NULL AND offline_batch_ref IS NULL AND '
 'offline_batch_sha IS NULL)\n'
 " OR (context_kind='offline_batch' AND run_id IS NULL AND attempt_id IS NULL AND routing_decision_id IS "
 'NULL AND operation_id IS NULL AND offline_batch_ref IS NOT NULL AND offline_batch_sha IS NOT NULL)\n'
 ' OR (context_kind IS NULL AND ((run_id IS NOT NULL AND attempt_id IS NOT NULL AND offline_batch_ref IS '
 'NULL) OR (run_id IS NULL AND attempt_id IS NULL AND offline_batch_ref IS NOT NULL AND offline_batch_sha IS '
 "NOT NULL) OR (purpose='routing' AND routing_decision_id IS NOT NULL AND parent_turn_id=routing_decision_id "
 'AND user_id IS NOT NULL AND conversation_id IS NOT NULL)))\n'
 '))',
 'ALTER TABLE model_invocations ADD CONSTRAINT ck_model_invocations_rg_purpose_valid CHECK (purpose IN '
 "('main','summarize','judge','expert','translation','embedding','rerank','ocr','routing','preference_extract','preference_conflict','conversation_title','skill_extract','automation'))",
 'ALTER TABLE operations ADD CONSTRAINT ck_operations_identity_operation_scope CHECK (scope_kind IN '
 "('account','conversation','task') AND actor_type IN ('human','automation','system') AND effect_policy IN "
 "('apply_current','save_only','control_only'))",
 'ALTER TABLE runs ADD CONSTRAINT ck_runs_identity_resume_not_self CHECK (resume_from_run_id IS NULL OR '
 'resume_from_run_id<>id)',
 'ALTER TABLE runs ADD CONSTRAINT ck_runs_runtime_governance_valid CHECK (scheduler_state IN '
 "('none','waiting','active','parked') AND run_kind IN ('coordinator','expert') AND expert_depth BETWEEN 0 "
 'AND 1 AND expert_family_accepted_count BETWEEN 0 AND 4 AND queue_wait_ms>=0 AND slot_epoch>=0)',
 "ALTER TABLE runs ADD CONSTRAINT ck_runs_scheduler_closure CHECK (workload_class IN ('standard','heavy') "
 "AND (scheduler_state='none' OR (pool_id IS NOT NULL AND arrival_seq IS NOT NULL AND first_queued_at IS NOT "
 "NULL)) AND (scheduler_state<>'active' OR (state='running' AND slot_expires_at IS NOT NULL)) AND "
 "(scheduler_state<>'parked' OR (state='running' AND slot_expires_at IS NULL)) AND "
 "(scheduler_state<>'waiting' OR (state IN ('queued','running') AND queue_entered_at IS NOT NULL AND "
 'queue_deadline_at IS NOT NULL)))',
 'ALTER TABLE user_preferences ADD CONSTRAINT ck_user_preferences_identity_preference_state CHECK (state IN '
 "('active','paused','revoked'))",
 'ALTER TABLE user_preferences ADD CONSTRAINT uq_identity_preference_owner UNIQUE (id, user_id)',
 'CREATE INDEX ix_personal_automation_definitions_next_scheduled_for_at ON automation_definitions '
 '(next_scheduled_for_at)',
 'CREATE INDEX ix_personal_automation_definitions_user_id_state ON automation_definitions (user_id, state)',
 'CREATE INDEX ix_personal_automation_occurrences_user_id_state_deadline_at ON automation_occurrences '
 '(user_id, state, deadline_at)',
 'CREATE INDEX ix_personal_automation_reports_user_id_generated_at ON automation_reports (user_id, '
 'generated_at)',
 "CREATE UNIQUE INDEX uq_rg_single_probe ON dependency_call_permits (circuit_id) WHERE permit_kind='probe' "
 "AND state IN ('admitted','sending')",
 'CREATE INDEX ix_rg_permit_expiry ON dependency_call_permits (expires_at) WHERE state IN '
 "('admitted','sending')",
 'CREATE INDEX ix_rg_permit_epoch ON dependency_call_permits (circuit_id, circuit_epoch, admitted_at)',
 'CREATE UNIQUE INDEX uq_governance_case_version ON governance_audit_events (case_id, case_version) WHERE '
 'case_id IS NOT NULL',
 'CREATE INDEX ix_personal_governance_audit_events_subject_type_s_e27f33cf4930 ON governance_audit_events '
 '(subject_type, subject_id, created_at)',
 'CREATE INDEX ix_personal_notifications_user_id_created_at ON notifications (user_id, created_at)',
 'CREATE UNIQUE INDEX uq_live_role_assignment ON role_assignments (user_id, role_key) WHERE revoked_at IS '
 'NULL',
 'CREATE INDEX ix_personal_skill_publications_channel_state_is_current ON skill_publications (channel, '
 'state, is_current)',
 'CREATE UNIQUE INDEX uq_skill_publications_current ON skill_publications (skill_id, channel) WHERE '
 "state='published' AND is_current",
 'CREATE INDEX ix_personal_skills_owner_user_id_state ON skills (owner_user_id, state)',
 'CREATE INDEX ix_identity_fact_scope ON user_preference_revisions (user_id, scope_kind, domain_key)',
 'CREATE INDEX ix_m3_evidence_records_source_kind_status ON evidence_records (source_kind, status)',
 'CREATE INDEX ix_m3_evidence_records_content_sha256 ON evidence_records (content_sha256)',
 'CREATE UNIQUE INDEX uq_identity_continue_message ON operations (user_id, task_id, source_message_id) WHERE '
 "operation_type='continue' AND source_message_id IS NOT NULL",
 'CREATE UNIQUE INDEX uq_rg_run_arrival ON runs (pool_id, arrival_seq) WHERE arrival_seq IS NOT NULL',
 'CREATE INDEX ix_rg_run_queue ON runs (pool_id, scheduler_state, arrival_seq)',
 'CREATE UNIQUE INDEX uq_identity_legacy_preference_key ON user_preferences (user_id, preference_key) WHERE '
 'preference_key IS NOT NULL',
 'ALTER TABLE conversations ADD CONSTRAINT fk_identity_conversations_title_source_message_i_f1d963881ca1 '
 'FOREIGN KEY(title_source_message_id, id, user_id) REFERENCES messages (id, conversation_id, user_id) ON '
 'DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE conversations ADD CONSTRAINT fk_identity_conversations_title_generation_opera_bdb9b2c56359 '
 'FOREIGN KEY(title_generation_operation_id, user_id) REFERENCES operations (id, user_id) ON DELETE RESTRICT '
 'DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE conversations ADD CONSTRAINT fk_identity_conversations_first_message_id_id_us_335de30c8a54 '
 'FOREIGN KEY(first_message_id, id, user_id) REFERENCES messages (id, conversation_id, user_id) ON DELETE '
 'RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE model_invocations ADD CONSTRAINT fk_rg_invocation_reservation FOREIGN KEY(reservation_id) '
 'REFERENCES model_call_reservations (id) DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE model_invocations ADD CONSTRAINT fk_rg_invocation_operation FOREIGN KEY(operation_id, user_id) '
 'REFERENCES operations (id, user_id) DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE operations ADD CONSTRAINT fk_identity_operations_conversation_id_user_id_d1492790484b FOREIGN '
 'KEY(conversation_id, user_id) REFERENCES conversations (id, user_id) ON DELETE RESTRICT DEFERRABLE '
 'INITIALLY DEFERRED',
 'ALTER TABLE operations ADD CONSTRAINT fk_identity_operations_source_message_id_user_id_472fb20972fe '
 'FOREIGN KEY(source_message_id, user_id) REFERENCES messages (id, user_id) ON DELETE RESTRICT DEFERRABLE '
 'INITIALLY DEFERRED',
 'ALTER TABLE runs ADD CONSTRAINT fk_rg_run_pool FOREIGN KEY(pool_id) REFERENCES scheduler_pools (id)',
 'ALTER TABLE runs ADD CONSTRAINT fk_rg_run_scheduler_owner FOREIGN KEY(pool_id, user_id) REFERENCES '
 'scheduler_owners (pool_id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE runs ADD CONSTRAINT fk_identity_runs_root_run_id_user_id_f088b616ae45 FOREIGN KEY(root_run_id, '
 'user_id) REFERENCES runs (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE runs ADD CONSTRAINT fk_identity_runs_resume_from_run_id_user_id_87deb75530aa FOREIGN '
 'KEY(resume_from_run_id, user_id) REFERENCES runs (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY '
 'DEFERRED',
 'ALTER TABLE user_preferences ADD CONSTRAINT fk_identity_user_preferences_id_current_revision_b3418494d2c0 '
 'FOREIGN KEY(id, current_revision_id, user_id) REFERENCES user_preference_revisions (preference_id, id, '
 'user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_definitions ADD CONSTRAINT '
 'fk_personal_automation_definitions_conversation_id_fd80f8fedf84 FOREIGN KEY(conversation_id, user_id) '
 'REFERENCES conversations (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_definitions ADD CONSTRAINT '
 'fk_personal_automation_definitions_task_id_conversation_tasks FOREIGN KEY(task_id) REFERENCES '
 'conversation_tasks (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_definitions ADD CONSTRAINT '
 'fk_personal_automation_definitions_active_occurren_83e1b2ca2f41 FOREIGN KEY(active_occurrence_id, id, '
 'user_id) REFERENCES automation_occurrences (id, definition_id, user_id) ON DELETE RESTRICT DEFERRABLE '
 'INITIALLY DEFERRED',
 'ALTER TABLE automation_definitions ADD CONSTRAINT fk_personal_automation_definitions_user_id_users FOREIGN '
 'KEY(user_id) REFERENCES users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_definitions ADD CONSTRAINT '
 'fk_personal_automation_definitions_current_revisio_945cb85d9c9d FOREIGN KEY(current_revision_id, id, '
 'user_id) REFERENCES automation_revisions (id, definition_id, user_id) ON DELETE RESTRICT DEFERRABLE '
 'INITIALLY DEFERRED',
 'ALTER TABLE automation_occurrences ADD CONSTRAINT fk_personal_automation_occurrences_user_id_users FOREIGN '
 'KEY(user_id) REFERENCES users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_occurrences ADD CONSTRAINT '
 'fk_personal_automation_occurrences_definition_id_u_d1c1c4c884c6 FOREIGN KEY(definition_id, user_id) '
 'REFERENCES automation_definitions (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_occurrences ADD CONSTRAINT '
 'fk_personal_automation_occurrences_operation_id_operations FOREIGN KEY(operation_id) REFERENCES operations '
 '(id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_occurrences ADD CONSTRAINT '
 'fk_personal_automation_occurrences_consent_event_i_bb15e1e8c017 FOREIGN KEY(consent_event_id) REFERENCES '
 'governance_audit_events (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_occurrences ADD CONSTRAINT '
 'fk_personal_automation_occurrences_report_id_automation_reports FOREIGN KEY(report_id) REFERENCES '
 'automation_reports (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_occurrences ADD CONSTRAINT '
 'fk_personal_automation_occurrences_revision_id_def_2b928239c724 FOREIGN KEY(revision_id, definition_id, '
 'user_id) REFERENCES automation_revisions (id, definition_id, user_id) ON DELETE RESTRICT DEFERRABLE '
 'INITIALLY DEFERRED',
 'ALTER TABLE automation_occurrences ADD CONSTRAINT fk_personal_automation_occurrences_run_id_user_id_runs '
 'FOREIGN KEY(run_id, user_id) REFERENCES runs (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY '
 'DEFERRED',
 'ALTER TABLE automation_reports ADD CONSTRAINT '
 'fk_personal_automation_reports_baseline_report_id__bb3965cfc929 FOREIGN KEY(baseline_report_id, '
 'definition_id, user_id) REFERENCES automation_reports (id, definition_id, user_id) ON DELETE RESTRICT '
 'DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_reports ADD CONSTRAINT '
 'fk_personal_automation_reports_occurrence_id_defin_8e028081124c FOREIGN KEY(occurrence_id, definition_id, '
 'user_id) REFERENCES automation_occurrences (id, definition_id, user_id) ON DELETE RESTRICT DEFERRABLE '
 'INITIALLY DEFERRED',
 'ALTER TABLE automation_reports ADD CONSTRAINT fk_personal_automation_reports_user_id_users FOREIGN '
 'KEY(user_id) REFERENCES users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_reports ADD CONSTRAINT '
 'fk_personal_automation_reports_candidate_build_ver_049cfbb5ee17 FOREIGN KEY(candidate_build_version_id, '
 'user_id) REFERENCES build_versions (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_revisions ADD CONSTRAINT '
 'fk_personal_automation_revisions_parent_revision_i_6016235a80b7 FOREIGN KEY(parent_revision_id) REFERENCES '
 'automation_revisions (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_revisions ADD CONSTRAINT fk_personal_automation_revisions_user_id_users FOREIGN '
 'KEY(user_id) REFERENCES users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_revisions ADD CONSTRAINT '
 'fk_personal_automation_revisions_definition_id_use_bfcbd696984a FOREIGN KEY(definition_id, user_id) '
 'REFERENCES automation_definitions (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_revisions ADD CONSTRAINT '
 'fk_personal_automation_revisions_skill_id_skill_re_185739b73d21 FOREIGN KEY(skill_id, skill_revision_id) '
 'REFERENCES skill_revisions (skill_id, id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_revisions ADD CONSTRAINT '
 'fk_personal_automation_revisions_fixed_requirement_2e35868e94cc FOREIGN KEY(fixed_requirement_revision_id) '
 'REFERENCES requirement_revisions (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_revisions ADD CONSTRAINT '
 'fk_personal_automation_revisions_consent_event_id__e0c7fd0d4e4d FOREIGN KEY(consent_event_id) REFERENCES '
 'governance_audit_events (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_revisions ADD CONSTRAINT '
 'fk_personal_automation_revisions_created_by_operat_8a4ac50bdf1d FOREIGN KEY(created_by_operation_id) '
 'REFERENCES operations (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_revisions ADD CONSTRAINT '
 'fk_personal_automation_revisions_model_cost_author_4d3ba3aba0c6 FOREIGN KEY(model_cost_authorization_id) '
 'REFERENCES model_cost_authorizations (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_revisions ADD CONSTRAINT '
 'fk_personal_automation_revisions_fixed_build_versi_f0bbfc8007f6 FOREIGN KEY(fixed_build_version_id) '
 'REFERENCES build_versions (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE automation_revisions ADD CONSTRAINT '
 'fk_personal_automation_revisions_skill_publication_9d38c00a9615 FOREIGN KEY(skill_publication_id) '
 'REFERENCES skill_publications (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE dependency_call_permits ADD CONSTRAINT fk_rg_dependency_call_permits_model_invocation_id '
 'FOREIGN KEY(model_invocation_id) REFERENCES model_invocations (id) ON DELETE RESTRICT DEFERRABLE INITIALLY '
 'DEFERRED',
 'ALTER TABLE dependency_call_permits ADD CONSTRAINT fk_rg_dependency_call_permits_run_id FOREIGN '
 'KEY(run_id) REFERENCES runs (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE dependency_call_permits ADD CONSTRAINT fk_rg_dependency_call_permits_attempt_id FOREIGN '
 'KEY(attempt_id) REFERENCES run_attempts (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE dependency_call_permits ADD CONSTRAINT fk_rg_dependency_call_permits_reservation_id FOREIGN '
 'KEY(reservation_id) REFERENCES model_call_reservations (id) ON DELETE RESTRICT DEFERRABLE INITIALLY '
 'DEFERRED',
 'ALTER TABLE dependency_call_permits ADD CONSTRAINT fk_rg_dependency_call_permits_circuit_id FOREIGN '
 'KEY(circuit_id) REFERENCES dependency_circuits (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE dependency_call_permits ADD CONSTRAINT fk_rg_permit_attempt FOREIGN KEY(attempt_id, run_id) '
 'REFERENCES run_attempts (id, run_id) DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE dependency_call_permits ADD CONSTRAINT fk_rg_dependency_call_permits_online_operation_id '
 'FOREIGN KEY(online_operation_id) REFERENCES operations (id) ON DELETE RESTRICT DEFERRABLE INITIALLY '
 'DEFERRED',
 'ALTER TABLE dependency_call_permits ADD CONSTRAINT fk_rg_dependency_call_permits_tool_execution_id FOREIGN '
 'KEY(tool_execution_id) REFERENCES tool_executions (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE dependency_circuits ADD CONSTRAINT fk_rg_circuit_probe FOREIGN KEY(id, probe_permit_id) '
 'REFERENCES dependency_call_permits (circuit_id, id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE dependency_circuits ADD CONSTRAINT fk_rg_dependency_circuits_policy_version_id FOREIGN '
 'KEY(policy_version_id) REFERENCES policy_versions (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE execution_plan_revisions ADD CONSTRAINT fk_rg_execution_plan_revisions_user_id FOREIGN '
 'KEY(user_id) REFERENCES users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE execution_plan_revisions ADD CONSTRAINT fk_rg_execution_plan_revisions_source_operation_id '
 'FOREIGN KEY(source_operation_id) REFERENCES operations (id) ON DELETE RESTRICT DEFERRABLE INITIALLY '
 'DEFERRED',
 'ALTER TABLE execution_plan_revisions ADD CONSTRAINT fk_rg_revision_plan_owner FOREIGN KEY(plan_id, '
 'user_id) REFERENCES execution_plans (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE execution_plan_revisions ADD CONSTRAINT fk_rg_execution_plan_revisions_plan_id FOREIGN '
 'KEY(plan_id) REFERENCES execution_plans (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE execution_plan_revisions ADD CONSTRAINT fk_rg_revision_parent_plan FOREIGN '
 'KEY(parent_revision_id, plan_id) REFERENCES execution_plan_revisions (id, plan_id) ON DELETE RESTRICT '
 'DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE execution_plan_revisions ADD CONSTRAINT fk_rg_execution_plan_revisions_requirement_revision_id '
 'FOREIGN KEY(requirement_revision_id) REFERENCES requirement_revisions (id) ON DELETE RESTRICT DEFERRABLE '
 'INITIALLY DEFERRED',
 'ALTER TABLE execution_plan_revisions ADD CONSTRAINT fk_rg_execution_plan_revisions_parent_revision_id '
 'FOREIGN KEY(parent_revision_id) REFERENCES execution_plan_revisions (id) ON DELETE RESTRICT DEFERRABLE '
 'INITIALLY DEFERRED',
 'ALTER TABLE execution_plan_revisions ADD CONSTRAINT fk_rg_revision_operation_owner FOREIGN '
 'KEY(source_operation_id, user_id) REFERENCES operations (id, user_id) ON DELETE RESTRICT DEFERRABLE '
 'INITIALLY DEFERRED',
 'ALTER TABLE execution_plans ADD CONSTRAINT fk_rg_plan_conversation_owner FOREIGN KEY(conversation_id, '
 'user_id) REFERENCES conversations (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE execution_plans ADD CONSTRAINT fk_rg_execution_plans_source_plan_id FOREIGN '
 'KEY(source_plan_id) REFERENCES execution_plans (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE execution_plans ADD CONSTRAINT fk_rg_plan_current FOREIGN KEY(id, current_revision_id) '
 'REFERENCES execution_plan_revisions (plan_id, id) DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE execution_plans ADD CONSTRAINT fk_rg_execution_plans_coordinator_run_id FOREIGN '
 'KEY(coordinator_run_id) REFERENCES runs (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE execution_plans ADD CONSTRAINT fk_rg_execution_plans_conversation_id FOREIGN '
 'KEY(conversation_id) REFERENCES conversations (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE execution_plans ADD CONSTRAINT fk_rg_execution_plans_user_id FOREIGN KEY(user_id) REFERENCES '
 'users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE execution_plans ADD CONSTRAINT fk_rg_plan_run_owner FOREIGN KEY(coordinator_run_id, user_id) '
 'REFERENCES runs (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE execution_plans ADD CONSTRAINT fk_rg_plan_requirement_owner FOREIGN '
 'KEY(requirement_revision_id, user_id) REFERENCES requirement_revisions (id, user_id) ON DELETE RESTRICT '
 'DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE execution_plans ADD CONSTRAINT fk_rg_execution_plans_task_id FOREIGN KEY(task_id) REFERENCES '
 'conversation_tasks (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE execution_plans ADD CONSTRAINT fk_rg_execution_plans_requirement_revision_id FOREIGN '
 'KEY(requirement_revision_id) REFERENCES requirement_revisions (id) ON DELETE RESTRICT DEFERRABLE INITIALLY '
 'DEFERRED',
 'ALTER TABLE execution_plans ADD CONSTRAINT fk_rg_plan_task_owner FOREIGN KEY(task_id, user_id, '
 'conversation_id) REFERENCES conversation_tasks (id, user_id, conversation_id) ON DELETE RESTRICT '
 'DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE expert_dispatches ADD CONSTRAINT fk_rg_expert_dispatches_profile_revision_id FOREIGN '
 'KEY(profile_revision_id) REFERENCES expert_profile_revisions (id) ON DELETE RESTRICT DEFERRABLE INITIALLY '
 'DEFERRED',
 'ALTER TABLE expert_dispatches ADD CONSTRAINT fk_rg_expert_dispatches_plan_step_execution_id FOREIGN '
 'KEY(plan_step_execution_id) REFERENCES plan_step_executions (id) ON DELETE RESTRICT DEFERRABLE INITIALLY '
 'DEFERRED',
 'ALTER TABLE expert_dispatches ADD CONSTRAINT fk_rg_dispatch_profile_revision FOREIGN KEY(profile_id, '
 'profile_revision_id) REFERENCES expert_profile_revisions (profile_id, id) ON DELETE RESTRICT DEFERRABLE '
 'INITIALLY DEFERRED',
 'ALTER TABLE expert_dispatches ADD CONSTRAINT fk_rg_dispatch_operation_owner FOREIGN '
 'KEY(child_operation_id, user_id) REFERENCES operations (id, user_id) ON DELETE RESTRICT DEFERRABLE '
 'INITIALLY DEFERRED',
 'ALTER TABLE expert_dispatches ADD CONSTRAINT fk_rg_expert_dispatches_model_cost_authorization_id FOREIGN '
 'KEY(model_cost_authorization_id) REFERENCES model_cost_authorizations (id) ON DELETE RESTRICT DEFERRABLE '
 'INITIALLY DEFERRED',
 'ALTER TABLE expert_dispatches ADD CONSTRAINT fk_rg_dispatch_child_owner FOREIGN KEY(child_run_id, user_id) '
 'REFERENCES runs (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE expert_dispatches ADD CONSTRAINT fk_rg_expert_dispatches_child_operation_id FOREIGN '
 'KEY(child_operation_id) REFERENCES operations (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE expert_dispatches ADD CONSTRAINT fk_rg_dispatch_parent_owner FOREIGN KEY(coordinator_run_id, '
 'user_id) REFERENCES runs (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE expert_dispatches ADD CONSTRAINT fk_rg_expert_dispatches_profile_id FOREIGN KEY(profile_id) '
 'REFERENCES expert_profiles (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE expert_dispatches ADD CONSTRAINT fk_rg_expert_dispatches_coordinator_run_id FOREIGN '
 'KEY(coordinator_run_id) REFERENCES runs (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE expert_dispatches ADD CONSTRAINT fk_rg_expert_dispatches_user_id FOREIGN KEY(user_id) '
 'REFERENCES users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE expert_dispatches ADD CONSTRAINT fk_rg_expert_dispatches_child_run_id FOREIGN '
 'KEY(child_run_id) REFERENCES runs (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE expert_dispatches ADD CONSTRAINT fk_rg_dispatch_cost_owner FOREIGN '
 'KEY(model_cost_authorization_id, user_id) REFERENCES model_cost_authorizations (id, user_id) ON DELETE '
 'RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE expert_profile_revisions ADD CONSTRAINT fk_rg_expert_profile_revisions_profile_id FOREIGN '
 'KEY(profile_id) REFERENCES expert_profiles (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE expert_profiles ADD CONSTRAINT fk_rg_profile_current FOREIGN KEY(id, published_revision_id) '
 'REFERENCES expert_profile_revisions (profile_id, id) DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE governance_audit_events ADD CONSTRAINT fk_personal_governance_audit_events_actor_user_id_users '
 'FOREIGN KEY(actor_user_id) REFERENCES users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE governance_audit_events ADD CONSTRAINT fk_personal_governance_audit_events_owner_user_id_users '
 'FOREIGN KEY(owner_user_id) REFERENCES users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE model_call_reservations ADD CONSTRAINT fk_rg_reservation_attempt_run FOREIGN KEY(attempt_id, '
 'run_id) REFERENCES run_attempts (id, run_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE model_call_reservations ADD CONSTRAINT fk_rg_model_call_reservations_operation_id FOREIGN '
 'KEY(operation_id) REFERENCES operations (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE model_call_reservations ADD CONSTRAINT fk_rg_model_call_reservations_attempt_id FOREIGN '
 'KEY(attempt_id) REFERENCES run_attempts (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE model_call_reservations ADD CONSTRAINT fk_rg_reservation_operation_owner FOREIGN '
 'KEY(operation_id, user_id) REFERENCES operations (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY '
 'DEFERRED',
 'ALTER TABLE model_call_reservations ADD CONSTRAINT fk_rg_reservation_run_owner FOREIGN KEY(run_id, '
 'user_id) REFERENCES runs (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE model_call_reservations ADD CONSTRAINT fk_rg_model_call_reservations_invocation_id FOREIGN '
 'KEY(invocation_id) REFERENCES model_invocations (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE model_call_reservations ADD CONSTRAINT fk_rg_model_call_reservations_user_id FOREIGN '
 'KEY(user_id) REFERENCES users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE model_call_reservations ADD CONSTRAINT fk_rg_model_call_reservations_run_id FOREIGN '
 'KEY(run_id) REFERENCES runs (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE model_call_reservations ADD CONSTRAINT fk_rg_model_call_reservations_authorization_id FOREIGN '
 'KEY(authorization_id) REFERENCES model_cost_authorizations (id) ON DELETE RESTRICT DEFERRABLE INITIALLY '
 'DEFERRED',
 'ALTER TABLE model_cost_authorizations ADD CONSTRAINT fk_rg_grant_approval FOREIGN KEY(approval_event_id) '
 'REFERENCES governance_audit_events (id)',
 'ALTER TABLE model_cost_authorizations ADD CONSTRAINT fk_rg_model_cost_authorizations_user_id FOREIGN '
 'KEY(user_id) REFERENCES users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE model_cost_authorizations ADD CONSTRAINT fk_rg_model_cost_authorizations_supersedes_id FOREIGN '
 'KEY(supersedes_id) REFERENCES model_cost_authorizations (id) ON DELETE RESTRICT DEFERRABLE INITIALLY '
 'DEFERRED',
 'ALTER TABLE notifications ADD CONSTRAINT fk_personal_notifications_user_id_users FOREIGN KEY(user_id) '
 'REFERENCES users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE notifications ADD CONSTRAINT fk_personal_notifications_definition_id_automation_definitions '
 'FOREIGN KEY(definition_id) REFERENCES automation_definitions (id) ON DELETE RESTRICT DEFERRABLE INITIALLY '
 'DEFERRED',
 'ALTER TABLE notifications ADD CONSTRAINT fk_personal_notifications_occurrence_id_automation_occurrences '
 'FOREIGN KEY(occurrence_id) REFERENCES automation_occurrences (id) ON DELETE RESTRICT DEFERRABLE INITIALLY '
 'DEFERRED',
 'ALTER TABLE notifications ADD CONSTRAINT fk_personal_notifications_report_id_definition_id__2732f6f19688 '
 'FOREIGN KEY(report_id, definition_id, user_id) REFERENCES automation_reports (id, definition_id, user_id) '
 'ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE plan_step_executions ADD CONSTRAINT fk_rg_plan_step_executions_plan_revision_id FOREIGN '
 'KEY(plan_revision_id) REFERENCES execution_plan_revisions (id) ON DELETE RESTRICT DEFERRABLE INITIALLY '
 'DEFERRED',
 'ALTER TABLE plan_step_executions ADD CONSTRAINT fk_rg_step_revision_plan FOREIGN KEY(plan_revision_id, '
 'plan_id) REFERENCES execution_plan_revisions (id, plan_id) ON DELETE RESTRICT DEFERRABLE INITIALLY '
 'DEFERRED',
 'ALTER TABLE plan_step_executions ADD CONSTRAINT fk_rg_plan_step_executions_reused_from_step_execution_id '
 'FOREIGN KEY(reused_from_step_execution_id) REFERENCES plan_step_executions (id) ON DELETE RESTRICT '
 'DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE plan_step_executions ADD CONSTRAINT fk_rg_plan_step_executions_plan_id FOREIGN KEY(plan_id) '
 'REFERENCES execution_plans (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE plan_step_executions ADD CONSTRAINT fk_rg_step_plan_owner FOREIGN KEY(plan_id, user_id) '
 'REFERENCES execution_plans (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE plan_step_executions ADD CONSTRAINT fk_rg_plan_step_executions_user_id FOREIGN KEY(user_id) '
 'REFERENCES users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE plan_step_executions ADD CONSTRAINT fk_rg_plan_step_executions_child_run_id FOREIGN '
 'KEY(child_run_id) REFERENCES runs (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE plan_step_executions ADD CONSTRAINT fk_rg_plan_step_executions_coordinator_run_id FOREIGN '
 'KEY(coordinator_run_id) REFERENCES runs (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE plan_step_executions ADD CONSTRAINT fk_rg_step_child_owner FOREIGN KEY(child_run_id, user_id) '
 'REFERENCES runs (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE plan_step_executions ADD CONSTRAINT fk_rg_plan_step_executions_source_tool_execution_id '
 'FOREIGN KEY(source_tool_execution_id) REFERENCES tool_executions (id) ON DELETE RESTRICT DEFERRABLE '
 'INITIALLY DEFERRED',
 'ALTER TABLE role_assignments ADD CONSTRAINT fk_personal_role_assignments_user_id_users FOREIGN '
 'KEY(user_id) REFERENCES users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE role_assignments ADD CONSTRAINT fk_personal_role_assignments_revoked_by_user_id_users FOREIGN '
 'KEY(revoked_by_user_id) REFERENCES users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE role_assignments ADD CONSTRAINT fk_personal_role_assignments_granted_by_user_id_users FOREIGN '
 'KEY(granted_by_user_id) REFERENCES users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE role_assignments ADD CONSTRAINT '
 'fk_personal_role_assignments_revoke_event_id_gover_10879e4cdbb1 FOREIGN KEY(revoke_event_id) REFERENCES '
 'governance_audit_events (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE role_assignments ADD CONSTRAINT '
 'fk_personal_role_assignments_grant_event_id_govern_8c6d194d143d FOREIGN KEY(grant_event_id) REFERENCES '
 'governance_audit_events (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE run_skill_bindings ADD CONSTRAINT '
 'fk_personal_run_skill_bindings_skill_id_revision_i_6836e6a7b30f FOREIGN KEY(skill_id, revision_id) '
 'REFERENCES skill_revisions (skill_id, id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE run_skill_bindings ADD CONSTRAINT fk_personal_run_skill_bindings_user_id_users FOREIGN '
 'KEY(user_id) REFERENCES users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE run_skill_bindings ADD CONSTRAINT fk_personal_run_skill_bindings_source_message_id_messages '
 'FOREIGN KEY(source_message_id) REFERENCES messages (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE run_skill_bindings ADD CONSTRAINT fk_personal_run_skill_bindings_run_id_user_id_runs FOREIGN '
 'KEY(run_id, user_id) REFERENCES runs (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE run_skill_bindings ADD CONSTRAINT '
 'fk_personal_run_skill_bindings_publication_id_skil_d408cd0d7d8b FOREIGN KEY(publication_id) REFERENCES '
 'skill_publications (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE scheduler_owners ADD CONSTRAINT fk_rg_scheduler_owners_pool_id FOREIGN KEY(pool_id) REFERENCES '
 'scheduler_pools (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE scheduler_owners ADD CONSTRAINT fk_rg_scheduler_owners_user_id FOREIGN KEY(user_id) REFERENCES '
 'users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE scheduler_pools ADD CONSTRAINT fk_rg_scheduler_pools_policy_version_id FOREIGN '
 'KEY(policy_version_id) REFERENCES policy_versions (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE skill_publications ADD CONSTRAINT '
 'fk_personal_skill_publications_supersedes_publicat_7f4359e375b3 FOREIGN KEY(supersedes_publication_id) '
 'REFERENCES skill_publications (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE skill_publications ADD CONSTRAINT '
 'fk_personal_skill_publications_review_event_id_gov_feb75f7c164f FOREIGN KEY(review_event_id) REFERENCES '
 'governance_audit_events (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE skill_publications ADD CONSTRAINT fk_personal_skill_publications_submitted_by_user_id_users '
 'FOREIGN KEY(submitted_by_user_id) REFERENCES users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE skill_publications ADD CONSTRAINT '
 'fk_personal_skill_publications_skill_id_revision_i_6a3168bc6b23 FOREIGN KEY(skill_id, revision_id) '
 'REFERENCES skill_revisions (skill_id, id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE skill_revisions ADD CONSTRAINT fk_personal_skill_revisions_created_by_user_id_users FOREIGN '
 'KEY(created_by_user_id) REFERENCES users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE skill_revisions ADD CONSTRAINT fk_personal_skill_revisions_source_publication_id__6b3669354813 '
 'FOREIGN KEY(source_publication_id) REFERENCES skill_publications (id) ON DELETE RESTRICT DEFERRABLE '
 'INITIALLY DEFERRED',
 'ALTER TABLE skill_revisions ADD CONSTRAINT fk_personal_skill_revisions_source_operation_id_operations '
 'FOREIGN KEY(source_operation_id) REFERENCES operations (id) ON DELETE RESTRICT DEFERRABLE INITIALLY '
 'DEFERRED',
 'ALTER TABLE skill_revisions ADD CONSTRAINT fk_personal_skill_revisions_copied_from_revision_i_b62b6c83cbca '
 'FOREIGN KEY(copied_from_revision_id) REFERENCES skill_revisions (id) ON DELETE RESTRICT DEFERRABLE '
 'INITIALLY DEFERRED',
 'ALTER TABLE skill_revisions ADD CONSTRAINT fk_personal_skill_revisions_skill_id_skills FOREIGN '
 'KEY(skill_id) REFERENCES skills (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE skills ADD CONSTRAINT fk_personal_skills_id_active_revision_id_skill_revisions FOREIGN KEY(id, '
 'active_revision_id) REFERENCES skill_revisions (skill_id, id) ON DELETE RESTRICT DEFERRABLE INITIALLY '
 'DEFERRED',
 'ALTER TABLE skills ADD CONSTRAINT fk_personal_skills_owner_user_id_users FOREIGN KEY(owner_user_id) '
 'REFERENCES users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE skills ADD CONSTRAINT fk_personal_skills_created_by_user_id_users FOREIGN '
 'KEY(created_by_user_id) REFERENCES users (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE skills ADD CONSTRAINT fk_personal_skills_id_latest_revision_id_skill_revisions FOREIGN KEY(id, '
 'latest_revision_id) REFERENCES skill_revisions (skill_id, id) ON DELETE RESTRICT DEFERRABLE INITIALLY '
 'DEFERRED',
 'ALTER TABLE user_preference_events ADD CONSTRAINT '
 'fk_identity_user_preference_events_preference_id_75e71d581adc FOREIGN KEY(preference_id, new_revision_id, '
 'user_id) REFERENCES user_preference_revisions (preference_id, id, user_id) ON DELETE RESTRICT DEFERRABLE '
 'INITIALLY DEFERRED',
 'ALTER TABLE user_preference_events ADD CONSTRAINT '
 'fk_identity_user_preference_events_preference_id_0a318c1fbd62 FOREIGN KEY(preference_id, user_id) '
 'REFERENCES user_preferences (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE user_preference_events ADD CONSTRAINT '
 'fk_identity_user_preference_events_operation_id__f2e1cd854e10 FOREIGN KEY(operation_id, user_id) '
 'REFERENCES operations (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE user_preference_events ADD CONSTRAINT '
 'fk_identity_user_preference_events_preference_id_616bdbdb26c4 FOREIGN KEY(preference_id, '
 'previous_revision_id, user_id) REFERENCES user_preference_revisions (preference_id, id, user_id) ON DELETE '
 'RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE user_preference_events ADD CONSTRAINT '
 'fk_identity_user_preference_events_source_messag_9b4d28d3cf66 FOREIGN KEY(source_message_id, user_id) '
 'REFERENCES messages (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE user_preference_revisions ADD CONSTRAINT '
 'fk_identity_user_preference_revisions_preference_46897055f1d4 FOREIGN KEY(preference_id, user_id) '
 'REFERENCES user_preferences (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE user_preference_revisions ADD CONSTRAINT '
 'fk_identity_user_preference_revisions_source_mes_7e210cb0b60c FOREIGN KEY(source_message_id, user_id) '
 'REFERENCES messages (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE user_preference_revisions ADD CONSTRAINT '
 'fk_identity_user_preference_revisions_source_ope_33b57fabf854 FOREIGN KEY(source_operation_id, user_id) '
 'REFERENCES operations (id, user_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'ALTER TABLE user_preference_revisions ADD CONSTRAINT '
 'fk_identity_user_preference_revisions_exception__7d6fd95ffb56 FOREIGN KEY(exception_of_preference_id, '
 'exception_of_revision_id, user_id) REFERENCES user_preference_revisions (preference_id, id, user_id) ON '
 'DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED',
 'UPDATE model_invocations SET context_kind=CASE\n'
 " WHEN run_id IS NOT NULL THEN 'run' WHEN routing_decision_id IS NOT NULL THEN 'conversation_turn'\n"
 " ELSE 'offline_batch' END WHERE context_kind IS NULL",
 'ALTER TABLE model_invocations ALTER COLUMN context_kind SET NOT NULL',
 'CREATE OR REPLACE FUNCTION identity_first_message_guard() RETURNS trigger LANGUAGE plpgsql AS $$\n'
 'DECLARE current_row conversations%ROWTYPE;\n'
 'BEGIN\n'
 ' SELECT * INTO current_row FROM conversations WHERE id=NEW.id;\n'
 ' IF current_row.first_client_message_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM messages m\n'
 '  WHERE m.id=current_row.first_message_id AND m.conversation_id=current_row.id AND '
 'm.user_id=current_row.user_id\n'
 "  AND m.role='user' AND m.client_message_id=current_row.first_client_message_id) THEN\n"
 "  RAISE EXCEPTION 'First message ownership must close' USING ERRCODE='23514'; END IF;\n"
 ' RETURN NEW;\n'
 'END $$',
 'CREATE CONSTRAINT TRIGGER identity_first_message AFTER INSERT OR UPDATE ON conversations\n'
 'DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION identity_first_message_guard()',
 'CREATE OR REPLACE FUNCTION identity_revision_guard() RETURNS trigger LANGUAGE plpgsql AS $$\n'
 'BEGIN\n'
 " IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Preference identity history is retained' USING ERRCODE='23514'; "
 'END IF;\n'
 " IF TG_OP='UPDATE' AND (OLD.redacted_at IS NOT NULL OR NEW.redacted_at IS NULL OR\n"
 '  '
 "(to_jsonb(NEW)-ARRAY['source_text','statement','normalized_conditions','parser_identity','redacted_at'])\n"
 '  IS DISTINCT FROM '
 "(to_jsonb(OLD)-ARRAY['source_text','statement','normalized_conditions','parser_identity','redacted_at'])) "
 'THEN\n'
 "  RAISE EXCEPTION 'Preference revisions only allow explicit content redaction' USING ERRCODE='23514'; END "
 'IF;\n'
 ' RETURN NEW;\n'
 'END $$',
 'CREATE TRIGGER identity_revision_immutable BEFORE UPDATE OR DELETE ON user_preference_revisions\n'
 'FOR EACH ROW EXECUTE FUNCTION identity_revision_guard()',
 'CREATE OR REPLACE FUNCTION identity_continuation_guard() RETURNS trigger LANGUAGE plpgsql AS $$\n'
 'BEGIN\n'
 " IF TG_OP='UPDATE' AND "
 '(NEW.root_run_id,NEW.resume_from_run_id,NEW.resume_checkpoint_ref,NEW.continuation_reason)\n'
 ' IS DISTINCT FROM '
 '(OLD.root_run_id,OLD.resume_from_run_id,OLD.resume_checkpoint_ref,OLD.continuation_reason) THEN\n'
 " RAISE EXCEPTION 'Continuation identity is immutable' USING ERRCODE='23514'; END IF;\n"
 ' IF NEW.resume_from_run_id IS NOT NULL AND (NEW.parent_run_id IS NOT NULL OR NEW.root_run_id IS DISTINCT '
 'FROM NEW.id OR\n'
 ' NOT EXISTS(SELECT 1 FROM runs r WHERE r.id=NEW.resume_from_run_id AND r.user_id=NEW.user_id\n'
 ' AND r.conversation_id=NEW.conversation_id AND r.task_id=NEW.task_id AND r.state IN '
 "('cancelled','failed'))) THEN\n"
 " RAISE EXCEPTION 'Explicit continuation must have a new cancellation root and owned source' USING "
 "ERRCODE='23514'; END IF;\n"
 ' RETURN NEW;\n'
 'END $$',
 'CREATE TRIGGER identity_continue_scope BEFORE INSERT OR UPDATE ON runs FOR EACH ROW EXECUTE FUNCTION '
 'identity_continuation_guard()',
 'CREATE OR REPLACE FUNCTION m2_operation_input_guard() RETURNS trigger LANGUAGE plpgsql AS $$\n'
 'BEGIN\n'
 ' IF NEW.input_payload IS DISTINCT FROM OLD.input_payload AND '
 'NEW.input_payload=\'{"redacted":true}\'::jsonb\n'
 " AND (to_jsonb(NEW)-ARRAY['input_payload','updated_at']) IS NOT DISTINCT FROM "
 "(to_jsonb(OLD)-ARRAY['input_payload','updated_at'])\n"
 ' AND EXISTS(SELECT 1 FROM user_preference_revisions r WHERE r.source_operation_id=OLD.id AND '
 'r.user_id=OLD.user_id AND r.redacted_at IS NOT NULL)\n'
 ' THEN RETURN NEW; END IF;\n'
 ' IF '
 '(NEW.user_id,NEW.operation_type,NEW.input_hash,NEW.input_payload,NEW.input_schema_version,NEW.base_build_version_id,\n'
 '     '
 'NEW.scope_kind,NEW.conversation_id,NEW.task_id,NEW.source_message_id,NEW.actor_type,NEW.actor_ref,NEW.effect_policy)\n'
 ' IS DISTINCT FROM '
 '(OLD.user_id,OLD.operation_type,OLD.input_hash,OLD.input_payload,OLD.input_schema_version,OLD.base_build_version_id,\n'
 '     '
 'OLD.scope_kind,OLD.conversation_id,OLD.task_id,OLD.source_message_id,OLD.actor_type,OLD.actor_ref,OLD.effect_policy)\n'
 ' OR (OLD.requirement_revision_id IS NOT NULL AND NEW.requirement_revision_id IS DISTINCT FROM '
 'OLD.requirement_revision_id) THEN\n'
 " RAISE EXCEPTION 'Operation inputs are immutable after acceptance' USING ERRCODE='23514'; END IF;\n"
 ' RETURN NEW;\n'
 'END $$',
 'CREATE OR REPLACE FUNCTION personal_approval_guard() RETURNS trigger LANGUAGE plpgsql AS $$\n'
 'BEGIN\n'
 " IF TG_TABLE_NAME='skill_publications' THEN\n"
 " IF NEW.state IN ('approved','published') THEN\n"
 '  IF NOT EXISTS(SELECT 1 FROM governance_audit_events e WHERE e.id=NEW.review_event_id\n'
 "   AND e.action='skill.publication.approve' AND e.subject_type='skill_publication'\n"
 "   AND e.subject_id=NEW.id AND e.snapshot_sha256=NEW.snapshot_sha256 AND e.outcome='applied')\n"
 "  THEN RAISE EXCEPTION 'publication approval mismatch' USING ERRCODE='23514'; END IF;\n"
 ' END IF;\n'
 " ELSIF TG_TABLE_NAME='automation_revisions' THEN\n"
 ' IF NEW.consent_event_id IS NOT NULL THEN\n'
 '  IF NOT EXISTS(SELECT 1 FROM governance_audit_events e WHERE e.id=NEW.consent_event_id\n'
 "   AND e.action='automation.authorization.approve' AND e.subject_type='automation_revision'\n"
 '   AND e.subject_id=NEW.id AND e.owner_user_id=NEW.user_id AND e.snapshot_sha256=NEW.input_sha256 AND '
 "e.outcome='applied')\n"
 "  THEN RAISE EXCEPTION 'automation consent mismatch' USING ERRCODE='23514'; END IF;\n"
 ' END IF;\n'
 ' END IF;\n'
 ' RETURN NEW;\n'
 'END $$',
 'CREATE CONSTRAINT TRIGGER personal_publication_approval AFTER INSERT OR UPDATE ON skill_publications\n'
 ' DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION personal_approval_guard()',
 'CREATE CONSTRAINT TRIGGER personal_automation_consent AFTER INSERT OR UPDATE ON automation_revisions\n'
 ' DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION personal_approval_guard()',
 'CREATE OR REPLACE FUNCTION personal_immutable_guard() RETURNS trigger LANGUAGE plpgsql AS $$\n'
 'DECLARE allowed text[];\n'
 'BEGIN\n'
 " IF TG_OP='DELETE' THEN RAISE EXCEPTION 'personal revision or audit is immutable' USING ERRCODE='23514'; "
 'END IF;\n'
 " IF TG_TABLE_NAME='skill_revisions' THEN\n"
 "  allowed=ARRAY['title','summary','body_markdown','domain_keys','capability_keys','tags','keywords',\n"
 "    'applicability','evidence_requirements','stop_conditions','source_refs','redacted_at'];\n"
 '  IF OLD.redacted_at IS NULL AND NEW.redacted_at IS NOT NULL\n'
 "   AND EXISTS(SELECT 1 FROM skills WHERE id=OLD.skill_id AND state='deleted')\n"
 '   AND to_jsonb(NEW)-allowed=to_jsonb(OLD)-allowed\n'
 '   AND NEW.title IS NULL AND NEW.summary IS NULL AND NEW.body_markdown IS NULL\n'
 '   AND cardinality(NEW.domain_keys)=0 AND cardinality(NEW.capability_keys)=0\n'
 '   AND cardinality(NEW.tags)=0 AND cardinality(NEW.keywords)=0\n'
 "   AND NEW.applicability='{}'::jsonb AND NEW.evidence_requirements='{}'::jsonb\n"
 "   AND NEW.stop_conditions='{}'::jsonb AND NEW.source_refs='[]'::jsonb THEN RETURN NEW; END IF;\n"
 ' END IF;\n'
 " RAISE EXCEPTION 'personal revision or audit is immutable' USING ERRCODE='23514';\n"
 'END $$',
 'CREATE TRIGGER personal_immutable_skill_revisions BEFORE UPDATE OR DELETE ON skill_revisions FOR EACH ROW '
 'EXECUTE FUNCTION personal_immutable_guard()',
 'CREATE TRIGGER personal_immutable_automation_revisions BEFORE UPDATE OR DELETE ON automation_revisions FOR '
 'EACH ROW EXECUTE FUNCTION personal_immutable_guard()',
 'CREATE TRIGGER personal_immutable_automation_reports BEFORE UPDATE OR DELETE ON automation_reports FOR '
 'EACH ROW EXECUTE FUNCTION personal_immutable_guard()',
 'CREATE TRIGGER personal_immutable_governance_audit_events BEFORE UPDATE OR DELETE ON '
 'governance_audit_events FOR EACH ROW EXECUTE FUNCTION personal_immutable_guard()',
 'CREATE OR REPLACE FUNCTION personal_publication_identity_guard() RETURNS trigger LANGUAGE plpgsql AS $$\n'
 'BEGIN\n'
 " IF TG_OP='DELETE' OR (TG_OP='UPDATE' AND\n"
 '  '
 "(to_jsonb(NEW)-ARRAY['state','is_current','review_event_id','lock_version','published_at','withdrawn_at','blocked_at','withdrawal_reason_code','block_reason_code'])\n"
 '  IS DISTINCT FROM '
 "(to_jsonb(OLD)-ARRAY['state','is_current','review_event_id','lock_version','published_at','withdrawn_at','blocked_at','withdrawal_reason_code','block_reason_code']))\n"
 " THEN RAISE EXCEPTION 'publication snapshot is immutable' USING ERRCODE='23514'; END IF;\n"
 " IF TG_OP='UPDATE' AND NEW.lock_version<>OLD.lock_version+1 THEN\n"
 "  RAISE EXCEPTION 'publication requires exact CAS increment' USING ERRCODE='23514'; END IF;\n"
 ' RETURN NEW;\n'
 'END $$',
 'CREATE TRIGGER personal_publication_identity BEFORE UPDATE OR DELETE ON skill_publications\n'
 ' FOR EACH ROW EXECUTE FUNCTION personal_publication_identity_guard()',
 'CREATE OR REPLACE FUNCTION personal_graph_guard() RETURNS trigger LANGUAGE plpgsql AS $$\n'
 'BEGIN\n'
 " IF TG_TABLE_NAME='skill_revisions' THEN\n"
 "  IF (NEW.source_kind='publication_copy') IS DISTINCT FROM (NEW.source_publication_id IS NOT NULL AND "
 'NEW.copied_from_revision_id IS NOT NULL)\n'
 "  OR (NEW.source_kind<>'publication_copy' AND (NEW.source_publication_id IS NOT NULL OR "
 'NEW.copied_from_revision_id IS NOT NULL)) THEN\n'
 "   RAISE EXCEPTION 'copy source identity missing' USING ERRCODE='23514'; END IF;\n"
 '  IF NEW.source_publication_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM skill_publications p\n'
 '   WHERE p.id=NEW.source_publication_id AND p.revision_id=NEW.copied_from_revision_id) THEN\n'
 "   RAISE EXCEPTION 'copy source mismatch' USING ERRCODE='23514'; END IF;\n"
 " ELSIF TG_TABLE_NAME='skill_publications' THEN\n"
 '  IF NOT EXISTS(SELECT 1 FROM skills s JOIN skill_revisions r ON r.skill_id=s.id\n'
 '   WHERE s.id=NEW.skill_id AND r.id=NEW.revision_id AND r.content_sha256=NEW.source_revision_sha256\n'
 "   AND ((s.owner_kind='platform' AND NEW.channel='platform') OR (s.owner_kind='user' AND "
 "NEW.channel='community'))) THEN\n"
 "   RAISE EXCEPTION 'publication root/channel mismatch' USING ERRCODE='23514'; END IF;\n"
 " ELSIF TG_TABLE_NAME='role_assignments' THEN\n"
 '  IF NOT EXISTS(SELECT 1 FROM governance_audit_events e WHERE e.id=NEW.grant_event_id AND '
 'e.subject_id=NEW.id\n'
 "   AND e.action='access.role.grant' AND e.outcome='applied' AND e.owner_user_id=NEW.user_id\n"
 '   AND ((NEW.granted_by_user_id IS NOT NULL AND e.actor_user_id=NEW.granted_by_user_id)\n'
 "    OR (NEW.granted_by_user_id IS NULL AND e.actor_kind='bootstrap'))) THEN\n"
 "   RAISE EXCEPTION 'role grant audit mismatch' USING ERRCODE='23514'; END IF;\n"
 '  IF NEW.revoke_event_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM governance_audit_events e\n'
 "   WHERE e.id=NEW.revoke_event_id AND e.subject_id=NEW.id AND e.action='access.role.revoke'\n"
 "   AND e.outcome='applied' AND e.actor_user_id=NEW.revoked_by_user_id) THEN\n"
 "   RAISE EXCEPTION 'role revoke audit mismatch' USING ERRCODE='23514'; END IF;\n"
 " ELSIF TG_TABLE_NAME='run_skill_bindings' THEN\n"
 '  IF NOT EXISTS(SELECT 1 FROM skills s JOIN skill_revisions r ON r.skill_id=s.id WHERE s.id=NEW.skill_id '
 'AND r.id=NEW.revision_id\n'
 '   AND ((NEW.publication_id IS NULL AND s.owner_user_id=NEW.user_id AND '
 'r.content_sha256=NEW.content_sha256)\n'
 '     OR EXISTS(SELECT 1 FROM skill_publications p WHERE p.id=NEW.publication_id AND p.skill_id=s.id\n'
 '       AND p.revision_id=r.id AND p.snapshot_sha256=NEW.content_sha256))) THEN\n'
 "   RAISE EXCEPTION 'run method reference mismatch' USING ERRCODE='23514'; END IF;\n"
 " ELSIF TG_TABLE_NAME='automation_definitions' THEN\n"
 '  IF NEW.task_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM conversation_tasks t\n'
 '   WHERE t.id=NEW.task_id AND t.user_id=NEW.user_id AND t.conversation_id=NEW.conversation_id) THEN\n'
 "   RAISE EXCEPTION 'automation task owner mismatch' USING ERRCODE='23514'; END IF;\n"
 "  IF NEW.state='enabled' AND NOT EXISTS(SELECT 1 FROM automation_revisions r WHERE "
 'r.id=NEW.current_revision_id\n'
 '   AND r.definition_id=NEW.id AND r.user_id=NEW.user_id AND r.consent_event_id IS NOT NULL) THEN\n'
 "   RAISE EXCEPTION 'enabled automation requires approved exact revision' USING ERRCODE='23514'; END IF;\n"
 ' END IF;\n'
 ' RETURN NEW;\n'
 'END $$',
 'CREATE CONSTRAINT TRIGGER personal_graph_skill_revisions AFTER INSERT OR UPDATE ON skill_revisions '
 'DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION personal_graph_guard()',
 'CREATE CONSTRAINT TRIGGER personal_graph_skill_publications AFTER INSERT OR UPDATE ON skill_publications '
 'DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION personal_graph_guard()',
 'CREATE CONSTRAINT TRIGGER personal_graph_role_assignments AFTER INSERT OR UPDATE ON role_assignments '
 'DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION personal_graph_guard()',
 'CREATE CONSTRAINT TRIGGER personal_graph_run_skill_bindings AFTER INSERT OR UPDATE ON run_skill_bindings '
 'DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION personal_graph_guard()',
 'CREATE CONSTRAINT TRIGGER personal_graph_automation_definitions AFTER INSERT OR UPDATE ON '
 'automation_definitions DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION personal_graph_guard()',
 'CREATE OR REPLACE FUNCTION personal_binding_identity_guard() RETURNS trigger LANGUAGE plpgsql AS $$\n'
 'BEGIN\n'
 " IF TG_OP='DELETE' OR to_jsonb(NEW)-ARRAY['load_state','last_checked_at','loaded_at','reason_code']\n"
 "  IS DISTINCT FROM to_jsonb(OLD)-ARRAY['load_state','last_checked_at','loaded_at','reason_code'] THEN\n"
 "  RAISE EXCEPTION 'method binding identity is immutable' USING ERRCODE='23514'; END IF;\n"
 ' RETURN NEW;\n'
 'END $$',
 'CREATE TRIGGER personal_binding_identity BEFORE UPDATE OR DELETE ON run_skill_bindings\n'
 ' FOR EACH ROW EXECUTE FUNCTION personal_binding_identity_guard()',
 'CREATE OR REPLACE FUNCTION personal_occurrence_identity_guard() RETURNS trigger LANGUAGE plpgsql AS $$\n'
 'BEGIN\n'
 " IF TG_OP='DELETE' OR "
 "to_jsonb(NEW)-ARRAY['run_id','state','reason_code','finished_at','report_id','error_detail']\n"
 '  IS DISTINCT FROM '
 "to_jsonb(OLD)-ARRAY['run_id','state','reason_code','finished_at','report_id','error_detail']\n"
 '  OR OLD.run_id IS NOT NULL AND NEW.run_id IS DISTINCT FROM OLD.run_id THEN\n'
 "  RAISE EXCEPTION 'automation occurrence inputs are immutable' USING ERRCODE='23514'; END IF;\n"
 " IF OLD.state NOT IN ('queued','running') AND NEW IS DISTINCT FROM OLD THEN\n"
 "  RAISE EXCEPTION 'automation occurrence is terminal' USING ERRCODE='23514'; END IF;\n"
 ' RETURN NEW;\n'
 'END $$',
 'CREATE TRIGGER personal_occurrence_identity BEFORE UPDATE OR DELETE ON automation_occurrences\n'
 ' FOR EACH ROW EXECUTE FUNCTION personal_occurrence_identity_guard()',
 'CREATE OR REPLACE FUNCTION rg_immutable() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN\n'
 " RAISE EXCEPTION 'Runtime revision is immutable' USING ERRCODE='23514'; END $$",
 'CREATE TRIGGER rg_immutable BEFORE UPDATE OR DELETE ON execution_plan_revisions FOR EACH ROW EXECUTE '
 'FUNCTION rg_immutable()',
 'CREATE OR REPLACE FUNCTION rg_authorization_guard() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN\n'
 " IF (to_jsonb(NEW)-ARRAY['state','closed_at','revocation_reason']) IS DISTINCT FROM\n"
 "    (to_jsonb(OLD)-ARRAY['state','closed_at','revocation_reason']) OR (OLD.state<>'active' AND "
 "NEW.state='active') THEN\n"
 " RAISE EXCEPTION 'Authorization terms immutable; closed grants cannot reactivate' USING ERRCODE='23514'; "
 'END IF;\n'
 ' RETURN NEW; END $$',
 'CREATE TRIGGER rg_authorization_guard BEFORE UPDATE ON model_cost_authorizations FOR EACH ROW EXECUTE '
 'FUNCTION rg_authorization_guard()',
 'CREATE OR REPLACE FUNCTION rg_owner_guard() RETURNS trigger LANGUAGE plpgsql AS $$ DECLARE owner_id uuid; '
 'BEGIN\n'
 " IF TG_TABLE_NAME='execution_plans' THEN\n"
 '  SELECT user_id INTO owner_id FROM runs WHERE id=NEW.coordinator_run_id;\n'
 " ELSIF TG_TABLE_NAME IN ('plan_step_executions','execution_plan_revisions') THEN\n"
 '  SELECT user_id INTO owner_id FROM execution_plans WHERE id=NEW.plan_id;\n'
 " ELSIF TG_TABLE_NAME='expert_dispatches' THEN\n"
 '  SELECT user_id INTO owner_id FROM runs WHERE id=NEW.coordinator_run_id;\n'
 ' ELSE SELECT user_id INTO owner_id FROM model_cost_authorizations WHERE id=NEW.authorization_id; END IF;\n'
 " IF owner_id IS NULL OR owner_id<>NEW.user_id THEN RAISE EXCEPTION 'Runtime owner mismatch' USING "
 "ERRCODE='23514'; END IF;\n"
 ' RETURN NEW; END $$',
 'CREATE TRIGGER rg_owner_guard BEFORE INSERT OR UPDATE ON execution_plans FOR EACH ROW EXECUTE FUNCTION '
 'rg_owner_guard()',
 'CREATE TRIGGER rg_owner_guard BEFORE INSERT OR UPDATE ON execution_plan_revisions FOR EACH ROW EXECUTE '
 'FUNCTION rg_owner_guard()',
 'CREATE TRIGGER rg_owner_guard BEFORE INSERT OR UPDATE ON plan_step_executions FOR EACH ROW EXECUTE '
 'FUNCTION rg_owner_guard()',
 'CREATE TRIGGER rg_owner_guard BEFORE INSERT OR UPDATE ON expert_dispatches FOR EACH ROW EXECUTE FUNCTION '
 'rg_owner_guard()',
 'CREATE TRIGGER rg_owner_guard BEFORE INSERT OR UPDATE ON model_call_reservations FOR EACH ROW EXECUTE '
 'FUNCTION rg_owner_guard()',
 'CREATE OR REPLACE FUNCTION rg_frozen_input_guard() RETURNS trigger LANGUAGE plpgsql AS $$ DECLARE allowed '
 'text[]; BEGIN\n'
 " IF TG_TABLE_NAME='expert_profile_revisions' THEN "
 "allowed=ARRAY['publication_state','state_version','published_at','withdrawn_at'];\n"
 " ELSIF TG_TABLE_NAME='expert_dispatches' THEN allowed=ARRAY['slot_released_at'];\n"
 " ELSIF TG_TABLE_NAME='model_call_reservations' THEN "
 "allowed=ARRAY['state','dispatch_started_at','settled_at','invocation_id','settlement_version','outcome_evidence_ref'];\n"
 ' ELSE '
 "allowed=ARRAY['state','epoch','row_version','eligible_failure_streak','recovery_failure_count','cooldown_seconds','opened_at','retry_at','rate_limited_until','config_state','disabled_at','disabled_reason','probe_permit_id','last_transition_at','last_outcome_code','updated_at']; "
 'END IF;\n'
 " IF (to_jsonb(NEW)-allowed) IS DISTINCT FROM (to_jsonb(OLD)-allowed) THEN RAISE EXCEPTION 'Runtime input "
 "is immutable' USING ERRCODE='23514'; END IF;\n"
 " IF TG_TABLE_NAME='model_call_reservations' AND (to_jsonb(OLD)->>'state') IN "
 "('settled','released_not_sent') AND (to_jsonb(NEW)->>'state')<>(to_jsonb(OLD)->>'state') THEN\n"
 " RAISE EXCEPTION 'Reservation is terminal' USING ERRCODE='23514'; END IF;\n"
 ' RETURN NEW; END $$',
 'CREATE TRIGGER rg_frozen_input BEFORE UPDATE ON expert_profile_revisions FOR EACH ROW EXECUTE FUNCTION '
 'rg_frozen_input_guard()',
 'CREATE TRIGGER rg_frozen_input BEFORE UPDATE ON expert_dispatches FOR EACH ROW EXECUTE FUNCTION '
 'rg_frozen_input_guard()',
 'CREATE TRIGGER rg_frozen_input BEFORE UPDATE ON model_call_reservations FOR EACH ROW EXECUTE FUNCTION '
 'rg_frozen_input_guard()',
 'CREATE TRIGGER rg_frozen_input BEFORE UPDATE ON dependency_circuits FOR EACH ROW EXECUTE FUNCTION '
 'rg_frozen_input_guard()',
 'CREATE OR REPLACE FUNCTION rg_permit_guard() RETURNS trigger LANGUAGE plpgsql AS $$ DECLARE circuit '
 'dependency_circuits; BEGIN\n'
 ' SELECT * INTO circuit FROM dependency_circuits WHERE id=NEW.circuit_id;\n'
 ' IF NEW.reservation_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM model_call_reservations r WHERE '
 'r.id=NEW.reservation_id AND r.call_id=NEW.call_id) THEN\n'
 " RAISE EXCEPTION 'Permit and reservation call mismatch' USING ERRCODE='23514'; END IF;\n"
 ' IF NEW.model_invocation_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM model_invocations m WHERE '
 'm.id=NEW.model_invocation_id AND m.call_id=NEW.call_id) THEN\n'
 " RAISE EXCEPTION 'Permit and invocation call mismatch' USING ERRCODE='23514'; END IF;\n"
 " IF NEW.permit_kind='probe' AND NEW.state IN ('admitted','sending') AND\n"
 "  (circuit.state<>'half_open' OR circuit.probe_permit_id IS DISTINCT FROM NEW.id OR "
 'circuit.epoch<>NEW.circuit_epoch) THEN\n'
 " RAISE EXCEPTION 'Probe circuit closure mismatch' USING ERRCODE='23514'; END IF;\n"
 ' RETURN NEW; END $$',
 'CREATE CONSTRAINT TRIGGER rg_permit_guard AFTER INSERT OR UPDATE ON dependency_call_permits DEFERRABLE '
 'INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION rg_permit_guard()',
 'CREATE OR REPLACE FUNCTION rg_grant_approval_guard() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN\n'
 ' IF NOT EXISTS(SELECT 1 FROM governance_audit_events e WHERE e.id=NEW.approval_event_id\n'
 "  AND e.owner_user_id=NEW.user_id AND e.action='model_cost.authorize' AND e.outcome='applied'\n"
 '  AND e.subject_id=NEW.id AND e.snapshot_sha256=NEW.authorized_payload_sha256) THEN\n'
 " RAISE EXCEPTION 'Authorization lacks exact approval' USING ERRCODE='23514'; END IF;\n"
 ' RETURN NEW; END $$',
 'CREATE CONSTRAINT TRIGGER rg_grant_approval_guard AFTER INSERT OR UPDATE ON model_cost_authorizations '
 'DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION rg_grant_approval_guard()',
 'CREATE OR REPLACE FUNCTION rg_dispatch_guard() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN\n'
 ' IF NOT EXISTS(SELECT 1 FROM runs child JOIN runs parent ON parent.id=NEW.coordinator_run_id\n'
 '  JOIN plan_step_executions s ON s.id=NEW.plan_step_execution_id JOIN execution_plans p ON p.id=s.plan_id\n'
 '  WHERE child.id=NEW.child_run_id AND child.operation_id=NEW.child_operation_id\n'
 '  AND child.parent_run_id=parent.id AND child.user_id=NEW.user_id AND parent.user_id=NEW.user_id\n'
 '  AND child.conversation_id=parent.conversation_id AND '
 'child.requirement_revision_id=parent.requirement_revision_id\n'
 "  AND child.deadline_at=parent.deadline_at AND child.run_kind='expert' AND child.expert_depth=1\n"
 '  AND s.coordinator_run_id=parent.id AND s.user_id=NEW.user_id AND p.coordinator_run_id=parent.id\n'
 '  AND s.child_run_id=child.id AND s.input_manifest_sha256=NEW.input_sha256) THEN\n'
 " RAISE EXCEPTION 'Expert dispatch closure mismatch' USING ERRCODE='23514'; END IF;\n"
 ' RETURN NEW; END $$',
 'CREATE CONSTRAINT TRIGGER rg_dispatch_guard AFTER INSERT OR UPDATE ON expert_dispatches DEFERRABLE '
 'INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION rg_dispatch_guard()',
 'CREATE OR REPLACE FUNCTION public.mt_invocation_context_guard()\n'
 ' RETURNS trigger\n'
 ' LANGUAGE plpgsql\n'
 'AS $function$\n'
 'DECLARE r runs%ROWTYPE;\n'
 'BEGIN\n'
 " IF NEW.context_kind='online_operation' THEN\n"
 ' IF NEW.operation_id IS NULL OR NOT EXISTS(SELECT 1 FROM operations o WHERE o.id=NEW.operation_id AND '
 'o.user_id=NEW.user_id) THEN\n'
 " RAISE EXCEPTION 'Online operation owner mismatch' USING ERRCODE='23514'; END IF;\n"
 ' RETURN NEW; END IF;\n'
 '\n'
 " IF TG_OP='UPDATE' AND "
 '(NEW.routing_decision_id,NEW.parent_turn_id,NEW.user_id,NEW.conversation_id,NEW.run_id,NEW.attempt_id,NEW.offline_batch_ref,NEW.offline_batch_sha) '
 'IS DISTINCT FROM '
 '(OLD.routing_decision_id,OLD.parent_turn_id,OLD.user_id,OLD.conversation_id,OLD.run_id,OLD.attempt_id,OLD.offline_batch_ref,OLD.offline_batch_sha) '
 'THEN\n'
 " RAISE EXCEPTION 'Invocation authority context is immutable' USING ERRCODE='23514'; END IF;\n"
 ' IF NEW.run_id IS NOT NULL THEN\n'
 '  SELECT * INTO r FROM runs WHERE id=NEW.run_id;\n'
 '  IF (NEW.user_id IS NOT NULL AND NEW.user_id<>r.user_id) OR (NEW.conversation_id IS NOT NULL AND '
 'NEW.conversation_id<>r.conversation_id) OR (NEW.parent_turn_id IS NOT NULL AND NEW.parent_turn_id IS '
 'DISTINCT FROM r.parent_turn_id) THEN\n'
 "  RAISE EXCEPTION 'Invocation differs from run context' USING ERRCODE='23514'; END IF;\n"
 ' END IF;\n'
 ' RETURN NEW;\n'
 'END $function$\n']
DOWN_SQL=['DO $$ BEGIN IF EXISTS(SELECT 1 FROM automation_definitions) OR EXISTS(SELECT 1 FROM '
 'automation_occurrences) OR EXISTS(SELECT 1 FROM automation_reports) OR EXISTS(SELECT 1 FROM '
 'automation_revisions) OR EXISTS(SELECT 1 FROM dependency_call_permits) OR EXISTS(SELECT 1 FROM '
 'dependency_circuits) OR EXISTS(SELECT 1 FROM execution_plan_revisions) OR EXISTS(SELECT 1 FROM '
 'execution_plans) OR EXISTS(SELECT 1 FROM expert_dispatches) OR EXISTS(SELECT 1 FROM '
 'expert_profile_revisions) OR EXISTS(SELECT 1 FROM expert_profiles) OR EXISTS(SELECT 1 FROM '
 'governance_audit_events) OR EXISTS(SELECT 1 FROM model_call_reservations) OR EXISTS(SELECT 1 FROM '
 'model_cost_authorizations) OR EXISTS(SELECT 1 FROM notifications) OR EXISTS(SELECT 1 FROM '
 'plan_step_executions) OR EXISTS(SELECT 1 FROM role_assignments) OR EXISTS(SELECT 1 FROM '
 'run_skill_bindings) OR EXISTS(SELECT 1 FROM scheduler_owners) OR EXISTS(SELECT 1 FROM scheduler_pools) OR '
 'EXISTS(SELECT 1 FROM skill_publications) OR EXISTS(SELECT 1 FROM skill_revisions) OR EXISTS(SELECT 1 FROM '
 'skills) OR EXISTS(SELECT 1 FROM user_preference_events) OR EXISTS(SELECT 1 FROM user_preference_revisions) '
 "THEN RAISE EXCEPTION 'Refuse downgrade with unified P1 history'; END IF; END $$",
 'CREATE OR REPLACE FUNCTION public.mt_invocation_context_guard()\n'
 ' RETURNS trigger\n'
 ' LANGUAGE plpgsql\n'
 'AS $function$\n'
 'DECLARE r runs%ROWTYPE;\n'
 'BEGIN\n'
 " IF TG_OP='UPDATE' AND "
 '(NEW.routing_decision_id,NEW.parent_turn_id,NEW.user_id,NEW.conversation_id,NEW.run_id,NEW.attempt_id,NEW.offline_batch_ref,NEW.offline_batch_sha) '
 'IS DISTINCT FROM '
 '(OLD.routing_decision_id,OLD.parent_turn_id,OLD.user_id,OLD.conversation_id,OLD.run_id,OLD.attempt_id,OLD.offline_batch_ref,OLD.offline_batch_sha) '
 'THEN\n'
 " RAISE EXCEPTION 'Invocation authority context is immutable' USING ERRCODE='23514'; END IF;\n"
 ' IF NEW.run_id IS NOT NULL THEN\n'
 '  SELECT * INTO r FROM runs WHERE id=NEW.run_id;\n'
 '  IF (NEW.user_id IS NOT NULL AND NEW.user_id<>r.user_id) OR (NEW.conversation_id IS NOT NULL AND '
 'NEW.conversation_id<>r.conversation_id) OR (NEW.parent_turn_id IS NOT NULL AND NEW.parent_turn_id IS '
 'DISTINCT FROM r.parent_turn_id) THEN\n'
 "  RAISE EXCEPTION 'Invocation differs from run context' USING ERRCODE='23514'; END IF;\n"
 ' END IF;\n'
 ' RETURN NEW;\n'
 'END $function$\n',
 'CREATE OR REPLACE FUNCTION public.m2_operation_input_guard()\n'
 ' RETURNS trigger\n'
 ' LANGUAGE plpgsql\n'
 'AS $function$\n'
 'BEGIN\n'
 ' IF '
 '(NEW.user_id,NEW.operation_type,NEW.input_hash,NEW.input_payload,NEW.input_schema_version,NEW.base_build_version_id)\n'
 ' IS DISTINCT FROM '
 '(OLD.user_id,OLD.operation_type,OLD.input_hash,OLD.input_payload,OLD.input_schema_version,OLD.base_build_version_id)\n'
 ' OR (OLD.requirement_revision_id IS NOT NULL AND NEW.requirement_revision_id IS DISTINCT FROM '
 'OLD.requirement_revision_id) THEN\n'
 " RAISE EXCEPTION 'Operation inputs are immutable after acceptance' USING ERRCODE='23514'; END IF;\n"
 ' RETURN NEW;\n'
 'END $function$\n',
 'DROP TRIGGER IF EXISTS identity_first_message ON conversations',
 'DROP TRIGGER IF EXISTS identity_continue_scope ON runs',
 'ALTER TABLE automation_definitions DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_definitions_conversation_id_fd80f8fedf84"',
 'ALTER TABLE automation_definitions DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_definitions_task_id_conversation_tasks"',
 'ALTER TABLE automation_definitions DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_definitions_active_occurren_83e1b2ca2f41"',
 'ALTER TABLE automation_definitions DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_definitions_user_id_users"',
 'ALTER TABLE automation_definitions DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_definitions_current_revisio_945cb85d9c9d"',
 'ALTER TABLE automation_occurrences DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_occurrences_user_id_users"',
 'ALTER TABLE automation_occurrences DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_occurrences_definition_id_u_d1c1c4c884c6"',
 'ALTER TABLE automation_occurrences DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_occurrences_operation_id_operations"',
 'ALTER TABLE automation_occurrences DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_occurrences_consent_event_i_bb15e1e8c017"',
 'ALTER TABLE automation_occurrences DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_occurrences_report_id_automation_reports"',
 'ALTER TABLE automation_occurrences DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_occurrences_revision_id_def_2b928239c724"',
 'ALTER TABLE automation_occurrences DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_occurrences_run_id_user_id_runs"',
 'ALTER TABLE automation_reports DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_reports_baseline_report_id__bb3965cfc929"',
 'ALTER TABLE automation_reports DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_reports_occurrence_id_defin_8e028081124c"',
 'ALTER TABLE automation_reports DROP CONSTRAINT IF EXISTS "fk_personal_automation_reports_user_id_users"',
 'ALTER TABLE automation_reports DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_reports_candidate_build_ver_049cfbb5ee17"',
 'ALTER TABLE automation_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_revisions_parent_revision_i_6016235a80b7"',
 'ALTER TABLE automation_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_revisions_user_id_users"',
 'ALTER TABLE automation_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_revisions_definition_id_use_bfcbd696984a"',
 'ALTER TABLE automation_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_revisions_skill_id_skill_re_185739b73d21"',
 'ALTER TABLE automation_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_revisions_fixed_requirement_2e35868e94cc"',
 'ALTER TABLE automation_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_revisions_consent_event_id__e0c7fd0d4e4d"',
 'ALTER TABLE automation_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_revisions_created_by_operat_8a4ac50bdf1d"',
 'ALTER TABLE automation_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_revisions_model_cost_author_4d3ba3aba0c6"',
 'ALTER TABLE automation_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_revisions_fixed_build_versi_f0bbfc8007f6"',
 'ALTER TABLE automation_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_personal_automation_revisions_skill_publication_9d38c00a9615"',
 'ALTER TABLE dependency_call_permits DROP CONSTRAINT IF EXISTS '
 '"fk_rg_dependency_call_permits_model_invocation_id"',
 'ALTER TABLE dependency_call_permits DROP CONSTRAINT IF EXISTS "fk_rg_dependency_call_permits_run_id"',
 'ALTER TABLE dependency_call_permits DROP CONSTRAINT IF EXISTS "fk_rg_dependency_call_permits_attempt_id"',
 'ALTER TABLE dependency_call_permits DROP CONSTRAINT IF EXISTS '
 '"fk_rg_dependency_call_permits_reservation_id"',
 'ALTER TABLE dependency_call_permits DROP CONSTRAINT IF EXISTS "fk_rg_dependency_call_permits_circuit_id"',
 'ALTER TABLE dependency_call_permits DROP CONSTRAINT IF EXISTS "fk_rg_permit_attempt"',
 'ALTER TABLE dependency_call_permits DROP CONSTRAINT IF EXISTS '
 '"fk_rg_dependency_call_permits_online_operation_id"',
 'ALTER TABLE dependency_call_permits DROP CONSTRAINT IF EXISTS '
 '"fk_rg_dependency_call_permits_tool_execution_id"',
 'ALTER TABLE dependency_circuits DROP CONSTRAINT IF EXISTS "fk_rg_circuit_probe"',
 'ALTER TABLE dependency_circuits DROP CONSTRAINT IF EXISTS "fk_rg_dependency_circuits_policy_version_id"',
 'ALTER TABLE execution_plan_revisions DROP CONSTRAINT IF EXISTS "fk_rg_execution_plan_revisions_user_id"',
 'ALTER TABLE execution_plan_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_rg_execution_plan_revisions_source_operation_id"',
 'ALTER TABLE execution_plan_revisions DROP CONSTRAINT IF EXISTS "fk_rg_revision_plan_owner"',
 'ALTER TABLE execution_plan_revisions DROP CONSTRAINT IF EXISTS "fk_rg_execution_plan_revisions_plan_id"',
 'ALTER TABLE execution_plan_revisions DROP CONSTRAINT IF EXISTS "fk_rg_revision_parent_plan"',
 'ALTER TABLE execution_plan_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_rg_execution_plan_revisions_requirement_revision_id"',
 'ALTER TABLE execution_plan_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_rg_execution_plan_revisions_parent_revision_id"',
 'ALTER TABLE execution_plan_revisions DROP CONSTRAINT IF EXISTS "fk_rg_revision_operation_owner"',
 'ALTER TABLE execution_plans DROP CONSTRAINT IF EXISTS "fk_rg_plan_conversation_owner"',
 'ALTER TABLE execution_plans DROP CONSTRAINT IF EXISTS "fk_rg_execution_plans_source_plan_id"',
 'ALTER TABLE execution_plans DROP CONSTRAINT IF EXISTS "fk_rg_plan_current"',
 'ALTER TABLE execution_plans DROP CONSTRAINT IF EXISTS "fk_rg_execution_plans_coordinator_run_id"',
 'ALTER TABLE execution_plans DROP CONSTRAINT IF EXISTS "fk_rg_execution_plans_conversation_id"',
 'ALTER TABLE execution_plans DROP CONSTRAINT IF EXISTS "fk_rg_execution_plans_user_id"',
 'ALTER TABLE execution_plans DROP CONSTRAINT IF EXISTS "fk_rg_plan_run_owner"',
 'ALTER TABLE execution_plans DROP CONSTRAINT IF EXISTS "fk_rg_plan_requirement_owner"',
 'ALTER TABLE execution_plans DROP CONSTRAINT IF EXISTS "fk_rg_execution_plans_task_id"',
 'ALTER TABLE execution_plans DROP CONSTRAINT IF EXISTS "fk_rg_execution_plans_requirement_revision_id"',
 'ALTER TABLE execution_plans DROP CONSTRAINT IF EXISTS "fk_rg_plan_task_owner"',
 'ALTER TABLE expert_dispatches DROP CONSTRAINT IF EXISTS "fk_rg_expert_dispatches_profile_revision_id"',
 'ALTER TABLE expert_dispatches DROP CONSTRAINT IF EXISTS "fk_rg_expert_dispatches_plan_step_execution_id"',
 'ALTER TABLE expert_dispatches DROP CONSTRAINT IF EXISTS "fk_rg_dispatch_profile_revision"',
 'ALTER TABLE expert_dispatches DROP CONSTRAINT IF EXISTS "fk_rg_dispatch_operation_owner"',
 'ALTER TABLE expert_dispatches DROP CONSTRAINT IF EXISTS '
 '"fk_rg_expert_dispatches_model_cost_authorization_id"',
 'ALTER TABLE expert_dispatches DROP CONSTRAINT IF EXISTS "fk_rg_dispatch_child_owner"',
 'ALTER TABLE expert_dispatches DROP CONSTRAINT IF EXISTS "fk_rg_expert_dispatches_child_operation_id"',
 'ALTER TABLE expert_dispatches DROP CONSTRAINT IF EXISTS "fk_rg_dispatch_parent_owner"',
 'ALTER TABLE expert_dispatches DROP CONSTRAINT IF EXISTS "fk_rg_expert_dispatches_profile_id"',
 'ALTER TABLE expert_dispatches DROP CONSTRAINT IF EXISTS "fk_rg_expert_dispatches_coordinator_run_id"',
 'ALTER TABLE expert_dispatches DROP CONSTRAINT IF EXISTS "fk_rg_expert_dispatches_user_id"',
 'ALTER TABLE expert_dispatches DROP CONSTRAINT IF EXISTS "fk_rg_expert_dispatches_child_run_id"',
 'ALTER TABLE expert_dispatches DROP CONSTRAINT IF EXISTS "fk_rg_dispatch_cost_owner"',
 'ALTER TABLE expert_profile_revisions DROP CONSTRAINT IF EXISTS "fk_rg_expert_profile_revisions_profile_id"',
 'ALTER TABLE expert_profiles DROP CONSTRAINT IF EXISTS "fk_rg_profile_current"',
 'ALTER TABLE governance_audit_events DROP CONSTRAINT IF EXISTS '
 '"fk_personal_governance_audit_events_actor_user_id_users"',
 'ALTER TABLE governance_audit_events DROP CONSTRAINT IF EXISTS '
 '"fk_personal_governance_audit_events_owner_user_id_users"',
 'ALTER TABLE model_call_reservations DROP CONSTRAINT IF EXISTS "fk_rg_reservation_attempt_run"',
 'ALTER TABLE model_call_reservations DROP CONSTRAINT IF EXISTS "fk_rg_model_call_reservations_operation_id"',
 'ALTER TABLE model_call_reservations DROP CONSTRAINT IF EXISTS "fk_rg_model_call_reservations_attempt_id"',
 'ALTER TABLE model_call_reservations DROP CONSTRAINT IF EXISTS "fk_rg_reservation_operation_owner"',
 'ALTER TABLE model_call_reservations DROP CONSTRAINT IF EXISTS "fk_rg_reservation_run_owner"',
 'ALTER TABLE model_call_reservations DROP CONSTRAINT IF EXISTS '
 '"fk_rg_model_call_reservations_invocation_id"',
 'ALTER TABLE model_call_reservations DROP CONSTRAINT IF EXISTS "fk_rg_model_call_reservations_user_id"',
 'ALTER TABLE model_call_reservations DROP CONSTRAINT IF EXISTS "fk_rg_model_call_reservations_run_id"',
 'ALTER TABLE model_call_reservations DROP CONSTRAINT IF EXISTS '
 '"fk_rg_model_call_reservations_authorization_id"',
 'ALTER TABLE model_cost_authorizations DROP CONSTRAINT IF EXISTS "fk_rg_grant_approval"',
 'ALTER TABLE model_cost_authorizations DROP CONSTRAINT IF EXISTS "fk_rg_model_cost_authorizations_user_id"',
 'ALTER TABLE model_cost_authorizations DROP CONSTRAINT IF EXISTS '
 '"fk_rg_model_cost_authorizations_supersedes_id"',
 'ALTER TABLE notifications DROP CONSTRAINT IF EXISTS "fk_personal_notifications_user_id_users"',
 'ALTER TABLE notifications DROP CONSTRAINT IF EXISTS '
 '"fk_personal_notifications_definition_id_automation_definitions"',
 'ALTER TABLE notifications DROP CONSTRAINT IF EXISTS '
 '"fk_personal_notifications_occurrence_id_automation_occurrences"',
 'ALTER TABLE notifications DROP CONSTRAINT IF EXISTS '
 '"fk_personal_notifications_report_id_definition_id__2732f6f19688"',
 'ALTER TABLE plan_step_executions DROP CONSTRAINT IF EXISTS "fk_rg_plan_step_executions_plan_revision_id"',
 'ALTER TABLE plan_step_executions DROP CONSTRAINT IF EXISTS "fk_rg_step_revision_plan"',
 'ALTER TABLE plan_step_executions DROP CONSTRAINT IF EXISTS '
 '"fk_rg_plan_step_executions_reused_from_step_execution_id"',
 'ALTER TABLE plan_step_executions DROP CONSTRAINT IF EXISTS "fk_rg_plan_step_executions_plan_id"',
 'ALTER TABLE plan_step_executions DROP CONSTRAINT IF EXISTS "fk_rg_step_plan_owner"',
 'ALTER TABLE plan_step_executions DROP CONSTRAINT IF EXISTS "fk_rg_plan_step_executions_user_id"',
 'ALTER TABLE plan_step_executions DROP CONSTRAINT IF EXISTS "fk_rg_plan_step_executions_child_run_id"',
 'ALTER TABLE plan_step_executions DROP CONSTRAINT IF EXISTS "fk_rg_plan_step_executions_coordinator_run_id"',
 'ALTER TABLE plan_step_executions DROP CONSTRAINT IF EXISTS "fk_rg_step_child_owner"',
 'ALTER TABLE plan_step_executions DROP CONSTRAINT IF EXISTS '
 '"fk_rg_plan_step_executions_source_tool_execution_id"',
 'ALTER TABLE role_assignments DROP CONSTRAINT IF EXISTS "fk_personal_role_assignments_user_id_users"',
 'ALTER TABLE role_assignments DROP CONSTRAINT IF EXISTS '
 '"fk_personal_role_assignments_revoked_by_user_id_users"',
 'ALTER TABLE role_assignments DROP CONSTRAINT IF EXISTS '
 '"fk_personal_role_assignments_granted_by_user_id_users"',
 'ALTER TABLE role_assignments DROP CONSTRAINT IF EXISTS '
 '"fk_personal_role_assignments_revoke_event_id_gover_10879e4cdbb1"',
 'ALTER TABLE role_assignments DROP CONSTRAINT IF EXISTS '
 '"fk_personal_role_assignments_grant_event_id_govern_8c6d194d143d"',
 'ALTER TABLE run_skill_bindings DROP CONSTRAINT IF EXISTS '
 '"fk_personal_run_skill_bindings_skill_id_revision_i_6836e6a7b30f"',
 'ALTER TABLE run_skill_bindings DROP CONSTRAINT IF EXISTS "fk_personal_run_skill_bindings_user_id_users"',
 'ALTER TABLE run_skill_bindings DROP CONSTRAINT IF EXISTS '
 '"fk_personal_run_skill_bindings_source_message_id_messages"',
 'ALTER TABLE run_skill_bindings DROP CONSTRAINT IF EXISTS '
 '"fk_personal_run_skill_bindings_run_id_user_id_runs"',
 'ALTER TABLE run_skill_bindings DROP CONSTRAINT IF EXISTS '
 '"fk_personal_run_skill_bindings_publication_id_skil_d408cd0d7d8b"',
 'ALTER TABLE scheduler_owners DROP CONSTRAINT IF EXISTS "fk_rg_scheduler_owners_pool_id"',
 'ALTER TABLE scheduler_owners DROP CONSTRAINT IF EXISTS "fk_rg_scheduler_owners_user_id"',
 'ALTER TABLE scheduler_pools DROP CONSTRAINT IF EXISTS "fk_rg_scheduler_pools_policy_version_id"',
 'ALTER TABLE skill_publications DROP CONSTRAINT IF EXISTS '
 '"fk_personal_skill_publications_supersedes_publicat_7f4359e375b3"',
 'ALTER TABLE skill_publications DROP CONSTRAINT IF EXISTS '
 '"fk_personal_skill_publications_review_event_id_gov_feb75f7c164f"',
 'ALTER TABLE skill_publications DROP CONSTRAINT IF EXISTS '
 '"fk_personal_skill_publications_submitted_by_user_id_users"',
 'ALTER TABLE skill_publications DROP CONSTRAINT IF EXISTS '
 '"fk_personal_skill_publications_skill_id_revision_i_6a3168bc6b23"',
 'ALTER TABLE skill_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_personal_skill_revisions_created_by_user_id_users"',
 'ALTER TABLE skill_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_personal_skill_revisions_source_publication_id__6b3669354813"',
 'ALTER TABLE skill_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_personal_skill_revisions_source_operation_id_operations"',
 'ALTER TABLE skill_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_personal_skill_revisions_copied_from_revision_i_b62b6c83cbca"',
 'ALTER TABLE skill_revisions DROP CONSTRAINT IF EXISTS "fk_personal_skill_revisions_skill_id_skills"',
 'ALTER TABLE skills DROP CONSTRAINT IF EXISTS "fk_personal_skills_id_active_revision_id_skill_revisions"',
 'ALTER TABLE skills DROP CONSTRAINT IF EXISTS "fk_personal_skills_owner_user_id_users"',
 'ALTER TABLE skills DROP CONSTRAINT IF EXISTS "fk_personal_skills_created_by_user_id_users"',
 'ALTER TABLE skills DROP CONSTRAINT IF EXISTS "fk_personal_skills_id_latest_revision_id_skill_revisions"',
 'ALTER TABLE user_preference_events DROP CONSTRAINT IF EXISTS '
 '"fk_identity_user_preference_events_preference_id_75e71d581adc"',
 'ALTER TABLE user_preference_events DROP CONSTRAINT IF EXISTS '
 '"fk_identity_user_preference_events_preference_id_0a318c1fbd62"',
 'ALTER TABLE user_preference_events DROP CONSTRAINT IF EXISTS '
 '"fk_identity_user_preference_events_operation_id__f2e1cd854e10"',
 'ALTER TABLE user_preference_events DROP CONSTRAINT IF EXISTS '
 '"fk_identity_user_preference_events_preference_id_616bdbdb26c4"',
 'ALTER TABLE user_preference_events DROP CONSTRAINT IF EXISTS '
 '"fk_identity_user_preference_events_source_messag_9b4d28d3cf66"',
 'ALTER TABLE user_preference_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_identity_user_preference_revisions_preference_46897055f1d4"',
 'ALTER TABLE user_preference_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_identity_user_preference_revisions_source_mes_7e210cb0b60c"',
 'ALTER TABLE user_preference_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_identity_user_preference_revisions_source_ope_33b57fabf854"',
 'ALTER TABLE user_preference_revisions DROP CONSTRAINT IF EXISTS '
 '"fk_identity_user_preference_revisions_exception__7d6fd95ffb56"',
 'ALTER TABLE user_preferences DROP CONSTRAINT '
 '"fk_identity_user_preferences_id_current_revision_b3418494d2c0"',
 'ALTER TABLE runs DROP CONSTRAINT "fk_identity_runs_resume_from_run_id_user_id_87deb75530aa"',
 'ALTER TABLE runs DROP CONSTRAINT "fk_identity_runs_root_run_id_user_id_f088b616ae45"',
 'ALTER TABLE runs DROP CONSTRAINT "fk_rg_run_scheduler_owner"',
 'ALTER TABLE runs DROP CONSTRAINT "fk_rg_run_pool"',
 'ALTER TABLE operations DROP CONSTRAINT "fk_identity_operations_source_message_id_user_id_472fb20972fe"',
 'ALTER TABLE operations DROP CONSTRAINT "fk_identity_operations_conversation_id_user_id_d1492790484b"',
 'ALTER TABLE model_invocations DROP CONSTRAINT "fk_rg_invocation_operation"',
 'ALTER TABLE model_invocations DROP CONSTRAINT "fk_rg_invocation_reservation"',
 'ALTER TABLE conversations DROP CONSTRAINT "fk_identity_conversations_first_message_id_id_us_335de30c8a54"',
 'ALTER TABLE conversations DROP CONSTRAINT "fk_identity_conversations_title_generation_opera_bdb9b2c56359"',
 'ALTER TABLE conversations DROP CONSTRAINT "fk_identity_conversations_title_source_message_i_f1d963881ca1"',
 'ALTER TABLE user_preferences DROP CONSTRAINT "uq_identity_preference_owner"',
 'ALTER TABLE user_preferences DROP CONSTRAINT "ck_user_preferences_identity_preference_state"',
 'ALTER TABLE runs DROP CONSTRAINT "ck_runs_scheduler_closure"',
 'ALTER TABLE runs DROP CONSTRAINT "ck_runs_runtime_governance_valid"',
 'ALTER TABLE runs DROP CONSTRAINT "ck_runs_identity_resume_not_self"',
 'ALTER TABLE operations DROP CONSTRAINT "ck_operations_identity_operation_scope"',
 'ALTER TABLE model_invocations DROP CONSTRAINT "ck_model_invocations_rg_purpose_valid"',
 'ALTER TABLE model_invocations DROP CONSTRAINT "ck_model_invocations_rg_invocation_context"',
 'ALTER TABLE conversations DROP CONSTRAINT "uq_identity_first_send"',
 'ALTER TABLE conversations DROP CONSTRAINT "ck_conversations_identity_title_state"',
 'DROP INDEX "uq_identity_legacy_preference_key"',
 'DROP INDEX "ix_rg_run_queue"',
 'DROP INDEX "uq_rg_run_arrival"',
 'DROP INDEX "uq_identity_continue_message"',
 'DROP INDEX "ix_m3_evidence_records_content_sha256"',
 'DROP INDEX "ix_m3_evidence_records_source_kind_status"',
 'DROP TABLE user_preference_revisions CASCADE',
 'DROP TABLE user_preference_events CASCADE',
 'DROP TABLE skills CASCADE',
 'DROP TABLE skill_revisions CASCADE',
 'DROP TABLE skill_publications CASCADE',
 'DROP TABLE scheduler_pools CASCADE',
 'DROP TABLE scheduler_owners CASCADE',
 'DROP TABLE run_skill_bindings CASCADE',
 'DROP TABLE role_assignments CASCADE',
 'DROP TABLE plan_step_executions CASCADE',
 'DROP TABLE notifications CASCADE',
 'DROP TABLE model_cost_authorizations CASCADE',
 'DROP TABLE model_call_reservations CASCADE',
 'DROP TABLE governance_audit_events CASCADE',
 'DROP TABLE expert_profiles CASCADE',
 'DROP TABLE expert_profile_revisions CASCADE',
 'DROP TABLE expert_dispatches CASCADE',
 'DROP TABLE execution_plans CASCADE',
 'DROP TABLE execution_plan_revisions CASCADE',
 'DROP TABLE dependency_circuits CASCADE',
 'DROP TABLE dependency_call_permits CASCADE',
 'DROP TABLE automation_revisions CASCADE',
 'DROP TABLE automation_reports CASCADE',
 'DROP TABLE automation_occurrences CASCADE',
 'DROP TABLE automation_definitions CASCADE',
 'ALTER TABLE users DROP COLUMN preference_profile_revision CASCADE',
 'ALTER TABLE user_preferences DROP COLUMN current_revision_id CASCADE',
 'ALTER TABLE runs DROP COLUMN expert_family_accepted_count CASCADE',
 'ALTER TABLE runs DROP COLUMN expert_depth CASCADE',
 'ALTER TABLE runs DROP COLUMN run_kind CASCADE',
 'ALTER TABLE runs DROP COLUMN slot_expires_at CASCADE',
 'ALTER TABLE runs DROP COLUMN slot_epoch CASCADE',
 'ALTER TABLE runs DROP COLUMN queue_deadline_at CASCADE',
 'ALTER TABLE runs DROP COLUMN queue_wait_ms CASCADE',
 'ALTER TABLE runs DROP COLUMN queue_entered_at CASCADE',
 'ALTER TABLE runs DROP COLUMN first_queued_at CASCADE',
 'ALTER TABLE runs DROP COLUMN arrival_seq CASCADE',
 'ALTER TABLE runs DROP COLUMN scheduler_state CASCADE',
 'ALTER TABLE runs DROP COLUMN workload_class CASCADE',
 'ALTER TABLE runs DROP COLUMN pool_id CASCADE',
 'ALTER TABLE runs DROP COLUMN continuation_reason CASCADE',
 'ALTER TABLE runs DROP COLUMN resume_checkpoint_ref CASCADE',
 'ALTER TABLE runs DROP COLUMN resume_from_run_id CASCADE',
 'ALTER TABLE runs DROP COLUMN root_run_id CASCADE',
 'ALTER TABLE operations DROP COLUMN effect_policy CASCADE',
 'ALTER TABLE operations DROP COLUMN actor_ref CASCADE',
 'ALTER TABLE operations DROP COLUMN actor_type CASCADE',
 'ALTER TABLE operations DROP COLUMN source_message_id CASCADE',
 'ALTER TABLE operations DROP COLUMN conversation_id CASCADE',
 'ALTER TABLE operations DROP COLUMN scope_kind CASCADE',
 'ALTER TABLE model_invocations DROP COLUMN reservation_id CASCADE',
 'ALTER TABLE model_invocations DROP COLUMN operation_id CASCADE',
 'ALTER TABLE model_invocations DROP COLUMN context_kind CASCADE',
 'ALTER TABLE conversations DROP COLUMN title_input_hash CASCADE',
 'ALTER TABLE conversations DROP COLUMN title_generation_operation_id CASCADE',
 'ALTER TABLE conversations DROP COLUMN title_source_message_id CASCADE',
 'ALTER TABLE conversations DROP COLUMN title_revision CASCADE',
 'ALTER TABLE conversations DROP COLUMN title_status CASCADE',
 'ALTER TABLE conversations DROP COLUMN title_source CASCADE',
 'ALTER TABLE conversations DROP COLUMN first_client_message_id CASCADE',
 'ALTER TABLE conversations DROP COLUMN first_message_id CASCADE',
 'DROP FUNCTION IF EXISTS identity_first_message_guard()',
 'DROP FUNCTION IF EXISTS identity_revision_guard()',
 'DROP FUNCTION IF EXISTS identity_continuation_guard()',
 'DROP FUNCTION IF EXISTS personal_approval_guard()',
 'DROP FUNCTION IF EXISTS personal_immutable_guard()',
 'DROP FUNCTION IF EXISTS personal_publication_identity_guard()',
 'DROP FUNCTION IF EXISTS personal_graph_guard()',
 'DROP FUNCTION IF EXISTS personal_binding_identity_guard()',
 'DROP FUNCTION IF EXISTS personal_occurrence_identity_guard()',
 'DROP FUNCTION IF EXISTS rg_immutable()',
 'DROP FUNCTION IF EXISTS rg_authorization_guard()',
 'DROP FUNCTION IF EXISTS rg_owner_guard()',
 'DROP FUNCTION IF EXISTS rg_frozen_input_guard()',
 'DROP FUNCTION IF EXISTS rg_permit_guard()',
 'DROP FUNCTION IF EXISTS rg_grant_approval_guard()',
 'DROP FUNCTION IF EXISTS rg_dispatch_guard()',
 'ALTER TABLE user_preferences ALTER COLUMN schema_version DROP DEFAULT',
 'ALTER TABLE user_preferences ALTER COLUMN preference_key SET NOT NULL',
 'ALTER TABLE model_invocations ADD CONSTRAINT "ck_model_invocations_online_offline_exclusive" CHECK '
 "((((purpose <> 'routing'::text) AND (routing_decision_id IS NULL) AND (run_id IS NOT NULL) AND (attempt_id "
 'IS NOT NULL) AND (offline_batch_ref IS NULL) AND (offline_batch_sha IS NULL)) OR ((purpose <> '
 "'routing'::text) AND (routing_decision_id IS NULL) AND (parent_turn_id IS NULL) AND (user_id IS NULL) AND "
 '(conversation_id IS NULL) AND (run_id IS NULL) AND (attempt_id IS NULL) AND (offline_batch_ref IS NOT '
 "NULL) AND (btrim(offline_batch_ref) <> ''::text) AND (offline_batch_sha IS NOT NULL)) OR ((purpose = "
 "'routing'::text) AND (routing_decision_id IS NOT NULL) AND (parent_turn_id IS NOT NULL) AND "
 '(parent_turn_id = routing_decision_id) AND (user_id IS NOT NULL) AND (conversation_id IS NOT NULL) AND '
 '(run_id IS NULL) AND (attempt_id IS NULL) AND (offline_batch_ref IS NULL) AND (offline_batch_sha IS NULL) '
 "AND (environment = 'online'::text))))",
 'ALTER TABLE model_invocations ADD CONSTRAINT "ck_model_invocations_purpose_valid" CHECK ((purpose = ANY '
 "(ARRAY['main'::text, 'summarize'::text, 'judge'::text, 'expert'::text, 'translation'::text, "
 "'embedding'::text, 'rerank'::text, 'ocr'::text, 'routing'::text])))",
 'ALTER TABLE user_preferences ADD CONSTRAINT "ck_user_preferences_state_valid" CHECK ((state = ANY '
 "(ARRAY['active'::text, 'revoked'::text])))",
 'ALTER TABLE user_preferences ADD CONSTRAINT "uq_m2_user_preferences_user_id_preference_key" UNIQUE '
 '(user_id, preference_key)']

def upgrade():
    for statement in UP_SQL: op.execute(sa.text(statement.replace(":", r"\:")))

def downgrade():
    for statement in DOWN_SQL: op.execute(sa.text(statement.replace(":", r"\:")))

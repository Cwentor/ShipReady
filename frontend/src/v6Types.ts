export interface FeatureNode {
 id:string;kind:'module'|'feature';label:string;path?:string|null;paths?:string[];
 capability:'RUNNABLE'|'STATIC_ONLY'|'BLOCKED';test_status:string;basis:string;verified_source?:boolean;children:FeatureNode[];
}
export interface FeatureTree {
 schema:string;project_id:string;revision:string;content_digest?:string;scope:unknown;nodes:FeatureNode[];
 inventory:unknown;capabilities:unknown;limitations:(string|{code:string;detail:string})[];
}
export type ReviewScope={projectId?:string;revision?:string;runId?:string;section?:'project'|'knowledge'|'analysis'|'cases'|'run';openImport?:boolean;caseId?:string}

export interface DemoGuide {
 project_id:string;baseline_revision:string;current_revision:string;baseline_run_id:string;current_run_id:string;problem_id:string;
 source_path:string;symbol:string;kind:'SYNTHETIC_PUBLIC_FIXTURE_REAL_RUN';label:string;expected:unknown;before_actual:unknown;after_actual:unknown;before:string;after:string;suggestion:string;limitations:string[];observed_comparison:unknown;model_calls:0;auto_apply:false;
}

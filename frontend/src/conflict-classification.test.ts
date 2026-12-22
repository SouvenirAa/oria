import {test} from 'node:test';
import assert from 'node:assert/strict';
import {ApiError,isRevisionConflict} from './api';

test('缺少换件条件和任务待确认不能因为HTTP409而冒充版本冲突',()=>{
 for(const code of ['TASK_SCOPE_NEEDS_CONFIRMATION','REQUIREMENT_MISSING','CLARIFICATION_REQUIRED','LIMIT'])assert.equal(isRevisionConflict(new ApiError(409,code,'需要补充条件')),false);
 assert.equal(isRevisionConflict(new ApiError(409,'VERSION_CONFLICT','版本更新')),true);
 assert.equal(isRevisionConflict(new ApiError(409,'TASK_REVISION_CONFLICT','任务更新')),true);
 assert.equal(isRevisionConflict(new ApiError(422,'VERSION_CONFLICT','无效条件')),false);
});

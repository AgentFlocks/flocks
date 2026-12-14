import { describe, expect, it } from 'vitest';

import { sceneSuiteErrorCode, sceneSuiteErrorMessage } from './sceneSuites';

function httpError(data: unknown) {
  return Object.assign(new Error('Request failed with status code 422'), { response: { data } });
}

describe('sceneSuiteErrorMessage', () => {
  it('shows the reason the server gave, in either of its shapes', () => {
    expect(sceneSuiteErrorMessage(httpError({ detail: '该套件需要单独授权' }), 'x')).toBe('该套件需要单独授权');
    expect(sceneSuiteErrorMessage(httpError({ detail: { code: 'c', message: '需要确认' } }), 'x')).toBe('需要确认');
    expect(sceneSuiteErrorMessage(
      httpError({ error: 'HTTPException', message: '「ai-redteam-workspace」1.1.0 需要新的授权' }),
      'x',
    )).toBe('「ai-redteam-workspace」1.1.0 需要新的授权');
    // A { code, message } refusal as the server wraps it.
    expect(sceneSuiteErrorMessage(
      httpError({ error: 'HTTPException', message: { code: 'scene_error', message: '已有同名分组' } }),
      'x',
    )).toBe('已有同名分组');
  });

  it('falls back to the error itself, then to the fallback', () => {
    expect(sceneSuiteErrorMessage(httpError({ message: '  ' }), 'x')).toBe('Request failed with status code 422');
    expect(sceneSuiteErrorMessage(null, '操作失败')).toBe('操作失败');
  });
});

describe('sceneSuiteErrorCode', () => {
  it('reads the code of a structured refusal from a request or a stream', () => {
    expect(sceneSuiteErrorCode(httpError({ error: 'HTTPException', message: { code: 'scene_busy', message: 'm' } }))).toBe('scene_busy');
    expect(sceneSuiteErrorCode(httpError({ detail: { code: 'scene_busy', message: 'm' } }))).toBe('scene_busy');
    expect(sceneSuiteErrorCode(Object.assign(new Error('m'), { detail: { code: 'scene_busy', message: 'm' } }))).toBe('scene_busy');
    expect(sceneSuiteErrorCode(httpError({ error: 'HTTPException', message: '纯文本' }))).toBeNull();
    expect(sceneSuiteErrorCode(new Error('x'))).toBeNull();
    expect(sceneSuiteErrorCode(null)).toBeNull();
  });
});

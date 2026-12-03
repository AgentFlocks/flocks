import { lazy, Suspense, useCallback, useEffect, useMemo, useState } from 'react';
import { AlertCircle, Loader2, Settings2 } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { HubSceneSuite } from '@/api/hub';
import { sceneSuitesAPI, type SceneConfigView } from '@/api/sceneSuites';
import ChatGuideDock, { type ChatGuideAction } from '@/components/common/ChatGuideDock';
import GuidedCreatePanel from '@/components/common/GuidedCreatePanel';
import type { ComposerPrefill } from '@/components/common/SessionChat';
import { useRexComposerControls } from '@/components/common/useRexComposerControls';
import { useSessionChat } from '@/hooks/useSessionChat';
import { displayName, isInstalled } from '../model';

const LazySessionChat = lazy(() => import('@/components/common/SessionChat'));

const DISPLAY = { collapseIntermediateSteps: true, processGroupsDefaultOpen: false };

/** The hidden context of a configuration conversation (never shown as a message). */
export function configContext(suite: HubSceneSuite, name: string): string {
  return [
    `你在 Flocks「场景管理 → 工作台」里协助用户配置场景「${name}」（场景 ID：${suite.id}，安装版本 ${suite.installedVersion || suite.version}）。`,
    `- 先调用 scene_config 工具（action="describe"，suite_id="${suite.id}"）读取场景声明的配置项和已保存的值；它是按需加载的工具，没有加载时先用 tool_search 选择 select:scene_config。`,
    '- 按必填项优先、被依赖的项在前的顺序逐项引导，用简短分项和例子说明需要的信息、可跳过的项和确认时点；用户一次提供多项时一并记录，已经提供的信息不重复询问，不要编造场景没有声明的配置项。',
    '- 保存分两步：先用要保存的值调用 action="save"（这一次只记录提议，不会保存），把这些值汇总给用户，请用户发送「确认保存」或「确认保存并验证」；用户发送后，用完全相同的值再调用一次 action="save"（「确认保存并验证」时传 validate=true）。值有改动就重新提议、重新确认。没有要保存的值（场景没有声明配置项，或值都已保存）时不要调用 save，用户要验证时调用 action="validate"。',
    '- 凭据类字段（密码、令牌、密钥）用 action="request_secret" 让用户在安全卡片里填写，不要在对话里索要、复述或记录凭据。',
    '- 验证只检查运行条件，不执行业务任务；验证通过后告诉用户可以点卡片上的「立即使用」，不要自己启动任务。场景没有声明配置项时说明无需填写，直接引导验证。',
    '- 对用户用中文、说业务含义，不要展示工具名、参数名或场景 ID。',
  ].join('\n');
}

/** The opening request of 配置场景: built from what the scene actually declares. */
export function configStarter(name: string, config: SceneConfigView | null): string {
  if (!config || !config.declared) {
    return `请引导我配置「${name}」：确认是否需要填写配置项，并完成运行条件验证。`;
  }
  if (config.fields.length === 0) {
    return `请引导我完成「${name}」的配置检查：这个场景无需填写配置项，请说明需要确认的运行条件并引导我验证。`;
  }
  const required = config.fields.filter((field) => field.required).map((field) => field.label);
  const optional = config.fields.filter((field) => !field.required).map((field) => field.label);
  const parts = [];
  if (required.length) parts.push(`必填项：${required.join('、')}`);
  if (optional.length) parts.push(`可选项：${optional.join('、')}`);
  return `请引导我配置「${name}」，梳理需要配置的项目和验证步骤（${parts.join('；')}），并说明需要提供的信息及校验要求。`;
}

function guideActions(name: string, config: SceneConfigView | null, fallbackState: string | null | undefined, t: (key: string) => string): ChatGuideAction[] {
  const group = t('workbench.guideGroup');
  const state = config?.state ?? fallbackState;
  const summary = { label: t('workbench.summary'), description: `${t('workbench.summary')}：${name}`, prompt: `请汇总「${name}」当前已保存的配置、配置状态和待补充的项目。`, group };
  const configure = { label: t('workbench.configure'), description: configStarter(name, config), prompt: configStarter(name, config), group };
  if (!config || config.missing.length > 0 || !state || state === 'unconfigured') return [configure, summary];
  if (state === 'pending') {
    return [{ label: t('workbench.saveAndCheck'), description: '确认保存并验证', prompt: '确认保存并验证', group }, summary];
  }
  if (state === 'failed') {
    return [
      { label: t('workbench.modify'), description: `请根据最近一次验证结果，引导我修复「${name}」的配置。`, prompt: `请根据最近一次验证结果，引导我修复「${name}」的配置。`, group },
      { label: t('workbench.check'), description: `请重新验证「${name}」的配置。`, prompt: `请重新验证「${name}」的配置。`, group },
      summary,
    ];
  }
  return [summary, { label: t('workbench.modify'), description: `请引导我修改「${name}」的配置，保留其他已保存的值。`, prompt: `请引导我修改「${name}」的配置，保留其他已保存的值。`, group }];
}

/**
 * 工作台: a Rex conversation that configures the scene. Nothing is sent
 * until the user sends it: a prompt only fills the message box (added after
 * what is already typed), and the conversation starts with the user's own
 * message. Each opening of the drawer starts a new conversation when the
 * user first sends; it is in the session history like any other.
 */
export default function SceneWorkbench({ suite, zh, onConfigChanged }: {
  suite: HubSceneSuite;
  zh: boolean;
  onConfigChanged?: () => void;
}) {
  const { t } = useTranslation('sceneSuites');
  const name = displayName(suite, zh);
  const controls = useRexComposerControls();
  const [config, setConfig] = useState<SceneConfigView | null>(null);
  // The first read ended, either way: a prompt offered before it would not name the scene's own fields.
  const [configRead, setConfigRead] = useState(false);
  const [prefill, setPrefill] = useState<ComposerPrefill | null>(null);
  const installed = isInstalled(suite);
  const allowed = installed && suite.canMaintain !== false;

  const chat = useSessionChat({
    title: `配置 · ${name}`,
    category: 'user',
    modelAuto: controls.rexModelAuto,
    contextMessage: configContext(suite, name),
  });

  const loadConfig = useCallback(async () => {
    if (!allowed) return;
    try {
      const { data } = await sceneSuitesAPI.config(suite.id);
      setConfig(data);
    } catch {
      setConfig(null);
    } finally {
      setConfigRead(true);
    }
  }, [allowed, suite.id]);

  useEffect(() => { void loadConfig(); }, [loadConfig, suite.configState]);

  // A save or a check in the conversation changes what the chips should offer.
  useEffect(() => {
    if (!chat.sessionId) return undefined;
    const timer = window.setInterval(() => {
      void loadConfig();
      onConfigChanged?.();
    }, 15_000);
    return () => window.clearInterval(timer);
  }, [chat.sessionId, loadConfig, onConfigChanged]);

  const actions = useMemo(
    () => (configRead ? guideActions(name, config, suite.configState, t) : []),
    [config, configRead, name, suite.configState, t],
  );
  const fill = useCallback((prompt: string) => {
    setPrefill({ id: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`, text: prompt, append: true });
  }, []);

  if (!installed) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-2 p-8 text-center">
        <Settings2 className="h-8 w-8 text-gray-300" aria-hidden="true" />
        <p className="text-sm font-semibold text-gray-800">{t('workbench.notInstalled')}</p>
        <p className="text-xs text-gray-500">{t('workbench.notInstalledHint')}</p>
      </div>
    );
  }
  if (!allowed) {
    return (
      <div className="flex h-full items-center justify-center p-8">
        <p className="flex items-center gap-2 text-sm text-gray-600">
          <AlertCircle className="h-4 w-4 text-amber-500" aria-hidden="true" />
          {t('workbench.noPermission')}
        </p>
      </div>
    );
  }
  if (chat.error) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 p-8">
        <p className="flex items-center gap-2 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-600">
          <AlertCircle className="h-4 w-4" aria-hidden="true" />
          {chat.error}
        </p>
        <button type="button" onClick={chat.retry} className="rounded-lg bg-red-600 px-4 py-2 text-sm text-white hover:bg-red-700">
          {t('empty.retry')}
        </button>
      </div>
    );
  }

  return (
    <Suspense fallback={<div className="flex h-full items-center justify-center"><Loader2 className="h-4 w-4 animate-spin text-gray-400" /></div>}>
      <LazySessionChat
        sessionId={chat.sessionId}
        live={!!chat.sessionId}
        placeholder={t('workbench.placeholder')}
        className="h-full"
        emptyText={t('workbench.empty')}
        display={DISPLAY}
        agentName={controls.rexAgentName}
        mentionAgents={controls.rexMentionAgents}
        model={controls.rexModel}
        modelAuto={controls.rexModelAuto}
        supportsVision={controls.rexSupportsVision}
        contextWindowTokens={controls.rexContextWindowTokens}
        toolbarSlot={controls.rexToolbarSlot}
        centerToolbarSlot={controls.rexCenterToolbarSlot}
        composerTextareaMinHeight={controls.rexComposerTextareaMinHeight}
        composerTextareaMaxHeight={controls.rexComposerTextareaMaxHeight}
        composerPrefill={prefill}
        initialOptimisticMessage={chat.pendingOptimisticMessage}
        onInitialOptimisticMessageConsumed={chat.consumePendingOptimisticMessage}
        onCreateAndSend={!chat.sessionId ? (text, imageParts, agentOverride, modelOverride, options) => chat.createAndSend({
          text,
          imageParts,
          agent: agentOverride || controls.rexAgentName,
          model: modelOverride === undefined ? controls.rexModel : modelOverride,
          modelAuto: controls.rexModelAuto,
          displayText: options?.displayText,
        }) : undefined}
        welcomeContent={(
          <GuidedCreatePanel
            emptyTitle={t('workbench.empty')}
            icon={<span className="text-sm font-bold">R</span>}
            title={t('workbench.title', { name: `「${name}」` })}
            description={t('workbench.description')}
            groups={[{ title: t('workbench.guideGroup'), actions }]}
            onStartPrompt={(prompt) => fill(prompt)}
          >
            {/* The check kept from the last run (an install's own, too): why the scene cannot be used. */}
            {suite.configState === 'failed' && config?.validation && !config.validation.ok && (
              <p role="alert" data-testid="scene-workbench-check-failed" className="mb-3 w-full rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-left text-xs leading-5 text-amber-800">
                {config.validation.message || config.validation.checks.filter((check) => !check.ok).map((check) => check.detail || check.label).join('；')}
              </p>
            )}
          </GuidedCreatePanel>
        )}
        conversationBottomSlot={({ sending, streaming, hasMessages }) => (
          hasMessages ? (
            <ChatGuideDock
              actions={actions}
              disabled={sending || streaming}
              collapseTitle={t('workbench.collapse')}
              expandTitle={t('workbench.expand')}
              onStartPrompt={(prompt) => fill(prompt)}
            />
          ) : null
        )}
      />
    </Suspense>
  );
}

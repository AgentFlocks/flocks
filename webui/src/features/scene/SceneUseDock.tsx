import { useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import ChatGuideDock from '@/components/common/ChatGuideDock';
import { sceneStartPrompt } from '@/pages/SceneSuites/useScene';

/**
 * 开始使用场景, above the message box of a session 立即使用 just opened for a
 * scene without a WebUI. The entry only fills the message box; it goes once
 * the user has sent the first message.
 */
export default function SceneUseDock({ name, sending, setInput, onSent }: {
  name: string;
  sending: boolean;
  setInput: (text: string) => void;
  onSent: () => void;
}) {
  const { t } = useTranslation('session');
  const wasSending = useRef(false);
  useEffect(() => {
    if (sending) {
      wasSending.current = true;
    } else if (wasSending.current) {
      wasSending.current = false;
      onSent();
    }
  }, [onSent, sending]);
  const prompt = sceneStartPrompt(name);
  return (
    <ChatGuideDock
      actions={[{ label: t('sceneCard.startUse', { defaultValue: '开始使用场景' }), description: prompt, prompt, group: t('sceneCard.startUseGroup', { defaultValue: '场景使用' }) }]}
      disabled={sending}
      collapseTitle={t('sceneCard.collapse', { defaultValue: '收起提示' })}
      expandTitle={t('sceneCard.expand', { defaultValue: '展开提示' })}
      onStartPrompt={(text) => setInput(text)}
    />
  );
}

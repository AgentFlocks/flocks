import registry, { type ExtensionChatToolCard } from '@ext/registry';
import type { MessagePart } from '@/types';

/** The extension card that draws this tool call, if one does. */
export function findChatToolCard(part: MessagePart): ExtensionChatToolCard | null {
  if (part.type !== 'tool' || !part.tool) return null;
  for (const card of registry.chatToolCards ?? []) {
    if (card.tool !== part.tool) continue;
    if (!card.isCard || card.isCard(part)) return card;
  }
  return null;
}

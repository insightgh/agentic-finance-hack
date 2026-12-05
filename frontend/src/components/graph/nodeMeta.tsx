import {
  ArrowLeftRight,
  BellRing,
  BookOpen,
  Bot,
  Brain,
  Banknote,
  FileText,
  GraduationCap,
  RotateCcw,
  ShieldCheck,
  Siren,
  TrendingUp,
  Circle,
} from 'lucide-react';
import type { ReactNode } from 'react';

const ICON_CLS = 'h-3.5 w-3.5';

export function nodeTypeIcon(type: string): ReactNode {
  switch (type) {
    case 'memory':
      return <Brain className={ICON_CLS} />;
    case 'evidence':
      return <ShieldCheck className={ICON_CLS} />;
    case 'agent_action':
      return <Bot className={ICON_CLS} />;
    case 'allocation':
      return <ArrowLeftRight className={ICON_CLS} />;
    case 'payment':
      return <Banknote className={ICON_CLS} />;
    case 'journal_entry':
      return <BookOpen className={ICON_CLS} />;
    case 'invoice':
      return <FileText className={ICON_CLS} />;
    case 'collection_action':
      return <BellRing className={ICON_CLS} />;
    case 'forecast':
      return <TrendingUp className={ICON_CLS} />;
    case 'incident':
      return <Siren className={ICON_CLS} />;
    case 'recovery':
      return <RotateCcw className={ICON_CLS} />;
    case 'lesson':
      return <GraduationCap className={ICON_CLS} />;
    default:
      return <Circle className={ICON_CLS} />;
  }
}

export function nodeTypeLabel(type: string): string {
  switch (type) {
    case 'agent_action':
      return 'agent action';
    case 'journal_entry':
      return 'journal entry';
    case 'collection_action':
      return 'collection action';
    default:
      return type;
  }
}

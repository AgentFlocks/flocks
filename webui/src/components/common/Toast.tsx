import { useState, useEffect, createContext, useContext, useCallback, ReactNode } from 'react';
import { X, CheckCircle, AlertCircle, AlertTriangle, Info } from 'lucide-react';
import { useTranslation } from 'react-i18next';

// Toast 类型
export type ToastType = 'success' | 'error' | 'warning' | 'info';

// 出现的位置：默认右上；不该挡住页面顶部操作区的提示放右下
export type ToastPlacement = 'top-right' | 'bottom-right';

export interface ToastMessage {
  id: string;
  type: ToastType;
  title: string;
  description?: string;
  duration?: number;
  placement?: ToastPlacement;
  // 点击穿透：卡片不拦截下面页面的点击和拖动，只有关闭按钮可点
  passThrough?: boolean;
}

interface ToastContextType {
  toasts: ToastMessage[];
  addToast: (toast: Omit<ToastMessage, 'id'>) => void;
  removeToast: (id: string) => void;
  // 便捷方法
  success: (title: string, description?: string) => void;
  error: (title: string, description?: string) => void;
  warning: (title: string, description?: string) => void;
  info: (title: string, description?: string) => void;
}

const ToastContext = createContext<ToastContextType | null>(null);

// 生成唯一 ID
const generateId = () => `toast-${Date.now()}-${Math.random().toString(36).slice(2, 9)}`;

// Toast Provider
export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<ToastMessage[]>([]);

  const addToast = useCallback((toast: Omit<ToastMessage, 'id'>) => {
    const id = generateId();
    const newToast: ToastMessage = {
      ...toast,
      id,
      duration: toast.duration ?? 5000,
    };
    setToasts((prev) => [...prev, newToast]);
  }, []);

  const removeToast = useCallback((id: string) => {
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  // 便捷方法
  const success = useCallback((title: string, description?: string) => {
    addToast({ type: 'success', title, description });
  }, [addToast]);

  const error = useCallback((title: string, description?: string) => {
    addToast({ type: 'error', title, description, duration: 8000 });
  }, [addToast]);

  const warning = useCallback((title: string, description?: string) => {
    addToast({ type: 'warning', title, description });
  }, [addToast]);

  const info = useCallback((title: string, description?: string) => {
    addToast({ type: 'info', title, description });
  }, [addToast]);

  return (
    <ToastContext.Provider value={{ toasts, addToast, removeToast, success, error, warning, info }}>
      {children}
      <ToastContainer toasts={toasts} removeToast={removeToast} />
    </ToastContext.Provider>
  );
}

// Hook 使用 toast
export function useToast() {
  const context = useContext(ToastContext);
  if (!context) {
    throw new Error('useToast must be used within a ToastProvider');
  }
  return context;
}

const silentToast = {
  addToast() {},
  success() {},
  error() {},
  warning() {},
  info() {},
};

export function useOptionalToast() {
  return useContext(ToastContext) ?? silentToast;
}

// Toast 配置
// 深色主题的全局映射（styles/index.css）不含 text-red-800 / text-green-800，
// 这里补上和映射同色的深色文字，否则深色背景上是暗红/暗绿字，看不清。
const toastConfig: Record<ToastType, { icon: typeof CheckCircle; className: string }> = {
  success: {
    icon: CheckCircle,
    className: 'bg-green-50 border-green-200 text-green-800 dark:text-green-300',
  },
  error: {
    icon: AlertCircle,
    className: 'bg-red-50 border-red-200 text-red-800 dark:text-rose-300',
  },
  warning: {
    icon: AlertTriangle,
    className: 'bg-yellow-50 border-yellow-200 text-yellow-800',
  },
  info: {
    icon: Info,
    className: 'bg-red-50 border-red-200 text-red-800 dark:text-rose-300',
  },
};

// 单个 Toast 组件
function Toast({ toast, onRemove }: { toast: ToastMessage; onRemove: () => void }) {
  const { t } = useTranslation('common');
  const config = toastConfig[toast.type];
  const Icon = config.icon;

  useEffect(() => {
    if (toast.duration && toast.duration > 0) {
      const timer = setTimeout(onRemove, toast.duration);
      return () => clearTimeout(timer);
    }
  }, [toast.duration, onRemove]);

  return (
    <div
      className={`flex items-start gap-3 p-4 rounded-lg border shadow-lg animate-slide-in ${config.className}`}
      role={toast.type === 'error' || toast.type === 'warning' ? 'alert' : 'status'}
    >
      <Icon className="w-5 h-5 flex-shrink-0 mt-0.5" />
      <div className="flex-1 min-w-0">
        <p className="font-medium text-sm">{toast.title}</p>
        {toast.description && (
          <p className="mt-1 text-sm opacity-80">{toast.description}</p>
        )}
      </div>
      <button
        onClick={onRemove}
        className="pointer-events-auto flex-shrink-0 p-1 rounded hover:bg-black/10 transition-colors"
        aria-label={t('button.close')}
      >
        <X className="w-4 h-4" />
      </button>
    </div>
  );
}

// Toast 容器
function ToastContainer({
  toasts,
  removeToast,
}: {
  toasts: ToastMessage[];
  removeToast: (id: string) => void;
}) {
  if (toasts.length === 0) return null;
  const top = toasts.filter((toast) => toast.placement !== 'bottom-right');
  const bottom = toasts.filter((toast) => toast.placement === 'bottom-right');

  const stack = (items: ToastMessage[], position: string) => (
    <div className={`fixed right-4 ${position} z-[100] flex w-[calc(100%-2rem)] max-w-sm flex-col gap-2 pointer-events-none`} aria-live="polite">
      {items.map((toast) => (
        // The tints of bg-*-50 are translucent in dark mode (styles/index.css),
        // which suits inline panels; a toast floats over content, so give it
        // an opaque base there.
        <div key={toast.id} className={`${toast.passThrough ? 'pointer-events-none' : 'pointer-events-auto'} rounded-lg dark:bg-zinc-900`}>
          <Toast toast={toast} onRemove={() => removeToast(toast.id)} />
        </div>
      ))}
    </div>
  );

  return (
    <>
      {top.length > 0 && stack(top, 'top-[4.25rem]')}
      {bottom.length > 0 && stack(bottom, 'bottom-4')}
    </>
  );
}

// 添加动画样式
const style = document.createElement('style');
style.textContent = `
  @keyframes slide-in {
    from {
      transform: translateX(100%);
      opacity: 0;
    }
    to {
      transform: translateX(0);
      opacity: 1;
    }
  }
  .animate-slide-in {
    animation: slide-in 0.3s ease-out;
  }
`;
document.head.appendChild(style);

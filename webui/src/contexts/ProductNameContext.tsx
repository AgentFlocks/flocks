import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import { uiConfigApi, type UIDisplayConfig } from '@/api/uiConfig';

const DEFAULT_PRODUCT_NAME = (import.meta.env.VITE_APP_NAME || 'Flocks').trim() || 'Flocks';
const DEFAULT_FAVICON_URL = '/favicon.svg';

interface ProductNameContextValue {
  /** Name shown in the UI: the configured display name, or the server default. */
  productName: string;
  /** Alias of `productName` for callers that read the display name explicitly. */
  displayName: string;
  configuredDisplayName: string | null;
  faviconUrl: string;
  hasCustomFavicon: boolean;
  /**
   * Mark beside the product name: the uploaded favicon, otherwise the Flocks logo.
   * A custom product name alone does not replace it; uploading a favicon does.
   */
  logoUrl: string | null;
  loading: boolean;
  refreshProductName: () => Promise<void>;
  updateProductName: (displayName: string | null) => Promise<void>;
  uploadProductFavicon: (file: File) => Promise<void>;
  resetProductFavicon: () => Promise<void>;
  /**
   * Names what this browser tab shows ahead of the product name in the tab's
   * title (a scene opened in a tab of its own); null leaves the product name alone.
   */
  setPageTitle: (title: string | null) => void;
}

const ProductNameContext = createContext<ProductNameContextValue>({
  productName: DEFAULT_PRODUCT_NAME,
  displayName: DEFAULT_PRODUCT_NAME,
  configuredDisplayName: null,
  faviconUrl: DEFAULT_FAVICON_URL,
  hasCustomFavicon: false,
  logoUrl: DEFAULT_FAVICON_URL,
  loading: true,
  refreshProductName: async () => undefined,
  updateProductName: async () => undefined,
  uploadProductFavicon: async () => undefined,
  resetProductFavicon: async () => undefined,
  setPageTitle: () => undefined,
});

function normalizeConfig(config: UIDisplayConfig): UIDisplayConfig {
  return {
    displayName: (config.displayName || DEFAULT_PRODUCT_NAME).trim() || DEFAULT_PRODUCT_NAME,
    configuredDisplayName: config.configuredDisplayName?.trim() || null,
    faviconUrl: config.faviconUrl?.trim() || null,
  };
}

function updateDocumentFavicon(href: string) {
  let icon = document.querySelector<HTMLLinkElement>('link[rel="icon"]');
  if (!icon) {
    icon = document.createElement('link');
    icon.rel = 'icon';
    document.head.appendChild(icon);
  }
  if (href === DEFAULT_FAVICON_URL) {
    icon.type = 'image/svg+xml';
  } else {
    icon.removeAttribute('type');
  }
  icon.href = href;
}

export function ProductNameProvider({ children }: { children: ReactNode }) {
  const [displayConfig, setDisplayConfig] = useState<UIDisplayConfig>({
    displayName: DEFAULT_PRODUCT_NAME,
    configuredDisplayName: null,
    faviconUrl: null,
  });
  const [loading, setLoading] = useState(true);
  const [pageTitle, setPageTitle] = useState<string | null>(null);

  const refreshProductName = useCallback(async () => {
    const next = normalizeConfig(await uiConfigApi.getDisplay());
    setDisplayConfig(next);
  }, []);

  const updateProductName = useCallback(async (displayName: string | null) => {
    const next = normalizeConfig(await uiConfigApi.update({ displayName }));
    setDisplayConfig(next);
  }, []);

  const uploadProductFavicon = useCallback(async (file: File) => {
    const next = normalizeConfig(await uiConfigApi.uploadFavicon(file));
    setDisplayConfig(next);
  }, []);

  const resetProductFavicon = useCallback(async () => {
    const next = normalizeConfig(await uiConfigApi.resetFavicon());
    setDisplayConfig(next);
  }, []);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    uiConfigApi.getDisplay()
      .then((config) => {
        if (!cancelled) {
          setDisplayConfig(normalizeConfig(config));
        }
      })
      .catch(() => {
        if (!cancelled) {
          setDisplayConfig({ displayName: DEFAULT_PRODUCT_NAME, configuredDisplayName: null, faviconUrl: null });
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    document.title = pageTitle ? `${pageTitle} - ${displayConfig.displayName}` : displayConfig.displayName;
  }, [displayConfig.displayName, pageTitle]);

  useEffect(() => {
    updateDocumentFavicon(displayConfig.faviconUrl || DEFAULT_FAVICON_URL);
  }, [displayConfig.faviconUrl]);

  const value = useMemo<ProductNameContextValue>(() => ({
    productName: displayConfig.displayName,
    displayName: displayConfig.displayName,
    configuredDisplayName: displayConfig.configuredDisplayName ?? null,
    faviconUrl: displayConfig.faviconUrl || DEFAULT_FAVICON_URL,
    hasCustomFavicon: Boolean(displayConfig.faviconUrl),
    logoUrl: displayConfig.faviconUrl || DEFAULT_FAVICON_URL,
    loading,
    refreshProductName,
    updateProductName,
    uploadProductFavicon,
    resetProductFavicon,
    setPageTitle,
  }), [
    displayConfig.configuredDisplayName,
    displayConfig.displayName,
    displayConfig.faviconUrl,
    loading,
    refreshProductName,
    resetProductFavicon,
    updateProductName,
    uploadProductFavicon,
  ]);

  return (
    <ProductNameContext.Provider value={value}>
      {children}
    </ProductNameContext.Provider>
  );
}

export function useProductName() {
  return useContext(ProductNameContext);
}

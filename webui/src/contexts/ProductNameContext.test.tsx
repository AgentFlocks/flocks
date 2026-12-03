import { useEffect } from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ProductNameProvider, useProductName } from "./ProductNameContext";

const { uiConfigApi } = vi.hoisted(() => ({
  uiConfigApi: {
    getDisplay: vi.fn(),
    resetFavicon: vi.fn(),
    update: vi.fn(),
    uploadFavicon: vi.fn(),
  },
}));

vi.mock("@/api/uiConfig", () => ({
  uiConfigApi,
}));

function ProductNames() {
  const { productName, displayName, configuredDisplayName, logoUrl } = useProductName();
  return (
    <div>
      <span data-testid="product-name">{productName}</span>
      <span data-testid="display-name">{displayName}</span>
      <span data-testid="configured-name">{configuredDisplayName ?? "(none)"}</span>
      <span data-testid="logo-url">{logoUrl ?? "none"}</span>
    </div>
  );
}

describe("ProductNameProvider", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("uses the server default name when no custom display name is configured", async () => {
    uiConfigApi.getDisplay.mockResolvedValue({
      displayName: "Flocks",
      configuredDisplayName: null,
      faviconUrl: null,
    });

    render(
      <ProductNameProvider>
        <ProductNames />
      </ProductNameProvider>,
    );

    await waitFor(() =>
      expect(screen.getByTestId("product-name")).toHaveTextContent("Flocks"),
    );
    expect(screen.getByTestId("display-name")).toHaveTextContent("Flocks");
    expect(screen.getByTestId("configured-name")).toHaveTextContent("(none)");
    expect(document.title).toBe("Flocks");
    expect(screen.getByTestId("logo-url")).toHaveTextContent("/favicon.svg");
  });

  it("uses the configured display name everywhere", async () => {
    uiConfigApi.getDisplay.mockResolvedValue({
      displayName: "Acme SOC",
      configuredDisplayName: "Acme SOC",
      faviconUrl: null,
    });

    render(
      <ProductNameProvider>
        <ProductNames />
      </ProductNameProvider>,
    );

    await waitFor(() =>
      expect(screen.getByTestId("product-name")).toHaveTextContent("Acme SOC"),
    );
    expect(screen.getByTestId("display-name")).toHaveTextContent("Acme SOC");
    expect(screen.getByTestId("configured-name")).toHaveTextContent("Acme SOC");
    // A custom name alone keeps the Flocks logo; only an uploaded favicon replaces it.
    expect(screen.getByTestId("logo-url")).toHaveTextContent("/favicon.svg");
  });

  it("uses the uploaded favicon as the logo", async () => {
    uiConfigApi.getDisplay.mockResolvedValue({
      displayName: "Acme SOC",
      configuredDisplayName: "Acme SOC",
      faviconUrl: "/api/config/ui-favicon?v=42",
    });

    render(
      <ProductNameProvider>
        <ProductNames />
      </ProductNameProvider>,
    );

    await waitFor(() =>
      expect(screen.getByTestId("logo-url")).toHaveTextContent("/api/config/ui-favicon?v=42"),
    );
  });

  it("names what the tab shows ahead of the product name in the tab's title", async () => {
    let resolveDisplay!: (config: unknown) => void;
    uiConfigApi.getDisplay.mockReturnValue(new Promise((resolve) => { resolveDisplay = resolve; }));
    function PageTitle({ title }: { title: string | null }) {
      const { setPageTitle } = useProductName();
      useEffect(() => {
        setPageTitle(title);
        return () => setPageTitle(null);
      }, [setPageTitle, title]);
      return null;
    }
    const tree = (title: string | null) => (
      <ProductNameProvider>
        <PageTitle title={title} />
      </ProductNameProvider>
    );

    const view = render(tree("漏洞管理"));
    await waitFor(() => expect(document.title).toBe("漏洞管理 - Flocks"));
    // The product name arriving later keeps the page's name in front.
    await act(async () => {
      resolveDisplay({ displayName: "Acme SOC", configuredDisplayName: "Acme SOC", faviconUrl: null });
    });
    await waitFor(() => expect(document.title).toBe("漏洞管理 - Acme SOC"));
    view.rerender(tree(null));
    await waitFor(() => expect(document.title).toBe("Acme SOC"));
  });

  it("falls back to the default name when the display config cannot be loaded", async () => {
    uiConfigApi.getDisplay.mockRejectedValue(new Error("offline"));

    render(
      <ProductNameProvider>
        <ProductNames />
      </ProductNameProvider>,
    );

    await waitFor(() =>
      expect(screen.getByTestId("product-name")).toHaveTextContent("Flocks"),
    );
  });
});

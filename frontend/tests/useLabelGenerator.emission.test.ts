import '@testing-library/jest-dom/vitest';
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { useLabelGenerator } from '../src/features/clients/components/useLabelGenerator';

const issueProductLabels = vi.fn();

vi.mock('../src/api/productLabelsApi', () => ({
  issueProductLabels: (...args: unknown[]) => issueProductLabels(...args),
}));

vi.mock('../src/features/clients/components/productLabelPayload', () => ({
  parseProductLabelPayload: () => ({ status: 'VALID', labelId: 'L1' }),
}));

vi.mock('../src/features/clients/components/labelBarcodePayload', () => ({
  isValidLabelCode: () => true,
  isValidLabelQuantity: () => true,
  tryBuildLabelBarcodePayload: () => ({ kind: 'code128', value: '1|1' }),
}));

const t = ((key: string) => key) as never;

describe('useLabelGenerator emission', () => {
  beforeEach(() => {
    issueProductLabels.mockReset();
    vi.spyOn(window, 'print').mockImplementation(() => undefined);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('reuses idempotency key on retry after failure', async () => {
    let rejectFirst = true;
    issueProductLabels.mockImplementation(async () => {
      if (rejectFirst) {
        rejectFirst = false;
        throw new Error('timeout');
      }
      return { items: [{ payload: 'D1|L1|SKU|1|CHK', label_id: 'L1', internal_code: 'SKU', quantity: 1 }] };
    });

    const { result } = renderHook(() =>
      useLabelGenerator({
        clientId: 'c1',
        clientName: 'Acme',
        supplierOptions: [],
        t,
        printActive: true,
      })
    );

    act(() => {
      result.current.setCode('SKU');
      result.current.setQuantity('1');
      result.current.handleBarcodeValidityChange(true);
    });

    await act(async () => {
      await result.current.handlePrint();
    });
    await act(async () => {
      await result.current.handlePrint();
    });

    expect(issueProductLabels).toHaveBeenCalledTimes(2);
    const key1 = issueProductLabels.mock.calls[0][2]?.idempotencyKey;
    const key2 = issueProductLabels.mock.calls[1][2]?.idempotencyKey;
    expect(key1).toBeTruthy();
    expect(key1).toBe(key2);
  });

  it('ignores stale response when client changes during async mint', async () => {
    let resolveMint: ((v: unknown) => void) | undefined;
    const mintPromise = new Promise((resolve) => {
      resolveMint = resolve;
    });
    issueProductLabels.mockReturnValue(mintPromise);

    const { result, rerender } = renderHook(
      (props: { clientId: string }) =>
        useLabelGenerator({
          clientId: props.clientId,
          clientName: 'Acme',
          supplierOptions: [],
          t,
          printActive: true,
        }),
      { initialProps: { clientId: 'c1' } }
    );

    act(() => {
      result.current.setCode('SKU');
      result.current.setQuantity('1');
      result.current.handleBarcodeValidityChange(true);
    });

    let printPromise: Promise<void> | undefined;
    act(() => {
      printPromise = result.current.handlePrint();
    });

    rerender({ clientId: 'c2' });

    await act(async () => {
      resolveMint?.({
        items: [{ payload: 'D1|L1|SKU|1|CHK', label_id: 'L1', internal_code: 'SKU', quantity: 1 }],
      });
      await printPromise;
    });

    expect(window.print).not.toHaveBeenCalled();
    expect(result.current.canReprint).toBe(false);
  });

  it('clears issuing on unmount while mint is pending', async () => {
    let resolveMint: ((v: unknown) => void) | undefined;
    const mintPromise = new Promise((resolve) => {
      resolveMint = resolve;
    });
    issueProductLabels.mockReturnValue(mintPromise);

    const { result, unmount } = renderHook(() =>
      useLabelGenerator({
        clientId: 'c1',
        clientName: 'Acme',
        supplierOptions: [],
        t,
        printActive: true,
      })
    );

    act(() => {
      result.current.setCode('SKU');
      result.current.setQuantity('1');
      result.current.handleBarcodeValidityChange(true);
    });

    act(() => {
      void result.current.handlePrint();
    });
    expect(result.current.issuing).toBe(true);

    unmount();

    await act(async () => {
      resolveMint?.({
        items: [{ payload: 'D1|L1|SKU|1|CHK', label_id: 'L1', internal_code: 'SKU', quantity: 1 }],
      });
    });

    expect(window.print).not.toHaveBeenCalled();
  });

  it('does not clear issuing for a newer operation when an older mint finishes', async () => {
    let resolveFirst: ((v: unknown) => void) | undefined;
    let resolveSecond: ((v: unknown) => void) | undefined;
    const firstPromise = new Promise((resolve) => {
      resolveFirst = resolve;
    });
    const secondPromise = new Promise((resolve) => {
      resolveSecond = resolve;
    });
    issueProductLabels
      .mockImplementationOnce(() => firstPromise)
      .mockImplementationOnce(() => secondPromise);

    const { result } = renderHook(() =>
      useLabelGenerator({
        clientId: 'c1',
        clientName: 'Acme',
        supplierOptions: [],
        t,
        printActive: true,
      })
    );

    act(() => {
      result.current.setCode('SKU');
      result.current.setQuantity('1');
      result.current.handleBarcodeValidityChange(true);
    });

    act(() => {
      void result.current.handlePrint();
    });
    expect(result.current.issuing).toBe(true);

    act(() => {
      result.current.invalidateIssued();
      void result.current.handlePrint();
    });
    expect(result.current.issuing).toBe(true);

    await act(async () => {
      resolveFirst?.({
        items: [{ payload: 'D1|L1|SKU|1|CHK', label_id: 'L1', internal_code: 'SKU', quantity: 1 }],
      });
      await Promise.resolve();
    });
    expect(result.current.issuing).toBe(true);
    expect(window.print).not.toHaveBeenCalled();

    await act(async () => {
      resolveSecond?.({
        items: [{ payload: 'D1|L2|SKU|1|CHK', label_id: 'L2', internal_code: 'SKU', quantity: 1 }],
      });
      await Promise.resolve();
    });
    expect(result.current.issuing).toBe(false);
    expect(window.print).toHaveBeenCalledTimes(1);
  });

  it('uses a new idempotency key for consecutive identical batches', async () => {
    issueProductLabels.mockResolvedValue({
      items: [{ payload: 'D1|L1|SKU|1|CHK', label_id: 'L1', internal_code: 'SKU', quantity: 1 }],
    });

    const { result } = renderHook(() =>
      useLabelGenerator({
        clientId: 'c1',
        clientName: 'Acme',
        supplierOptions: [],
        t,
        printActive: true,
      })
    );

    act(() => {
      result.current.setCode('SKU');
      result.current.setQuantity('1');
      result.current.handleBarcodeValidityChange(true);
    });

    await act(async () => {
      await result.current.handlePrint();
    });
    await act(async () => {
      await result.current.handlePrint();
    });

    expect(issueProductLabels).toHaveBeenCalledTimes(2);
    const key1 = issueProductLabels.mock.calls[0][2]?.idempotencyKey;
    const key2 = issueProductLabels.mock.calls[1][2]?.idempotencyKey;
    expect(key1).toBeTruthy();
    expect(key2).toBeTruthy();
    expect(key1).not.toBe(key2);
  });

  it('reprint does not call issue API', async () => {
    issueProductLabels.mockResolvedValue({
      items: [{ payload: 'D1|L1|SKU|1|CHK', label_id: 'L1', internal_code: 'SKU', quantity: 1 }],
    });

    const { result } = renderHook(() =>
      useLabelGenerator({
        clientId: 'c1',
        clientName: 'Acme',
        supplierOptions: [],
        t,
        printActive: true,
      })
    );

    act(() => {
      result.current.setCode('SKU');
      result.current.setQuantity('1');
      result.current.handleBarcodeValidityChange(true);
    });

    await act(async () => {
      await result.current.handlePrint();
    });

    vi.mocked(window.print).mockClear();
    issueProductLabels.mockClear();

    act(() => {
      result.current.handleReprint();
    });

    expect(issueProductLabels).not.toHaveBeenCalled();
    expect(window.print).toHaveBeenCalled();
  });
});
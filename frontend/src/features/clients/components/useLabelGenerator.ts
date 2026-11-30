import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import type { TFunction } from 'i18next';
import { issuePortalProductLabels, issueProductLabels } from '../../../api/productLabelsApi';
import { getApiErrorMessage } from '../../../utils/apiErrors';
import {
  isValidLabelCode,
  isValidLabelQuantity,
  tryBuildLabelBarcodePayload,
} from './labelBarcodePayload';
import {
  buildLabelEmissionFingerprint,
  createLabelEmissionIntent,
  type LabelEmissionIntent,
} from './labelEmissionIntent';
import {
  buildLabelPrintFilename,
  clampLabelCopies,
  LABEL_COPIES_MAX,
  LABEL_COPIES_MIN,
  type LabelSheetData,
} from './labelPrintUtils';
import { parseProductLabelPayload } from './productLabelPayload';
import { buildLabelGeneratorSheetData } from './labelGeneratorSheetData';

const EMPTY_SUPPLIER_VALUE = '';

export interface LabelPrintSnapshot {
  sheetData: LabelSheetData;
  operationId: number;
}

export interface UseLabelGeneratorOptions {
  clientId: string;
  clientName: string;
  supplierOptions: { id: string; name: string }[];
  t: TFunction;
  /** When false, print portal is not mounted (dialog closed). Default true for page mode. */
  printActive?: boolean;
  /** Mint via /label-portal/product-labels (DB portal account, not Conteo client). */
  portalMint?: boolean;
  /** Free-text supplier name (portal accounts without Conteo suppliers). */
  manualSupplier?: boolean;
}

type IntentPhase = 'pending' | 'completed';

type TrackedIntent = LabelEmissionIntent & { phase: IntentPhase };

export function useLabelGenerator({
  clientId,
  clientName,
  supplierOptions,
  t,
  printActive = true,
  portalMint = false,
  manualSupplier = false,
}: UseLabelGeneratorOptions) {
  const [supplierId, setSupplierId] = useState(EMPTY_SUPPLIER_VALUE);
  const [supplierNameManual, setSupplierNameManual] = useState('');
  const [countedBy, setCountedBy] = useState('');
  const [code, setCode] = useState('');
  const [quantity, setQuantity] = useState('');
  const [lot, setLot] = useState('');
  const [expiry, setExpiry] = useState('');
  const [description, setDescription] = useState('');
  const [observations, setObservations] = useState('');
  const [copiesInput, setCopiesInput] = useState('1');
  const [codeError, setCodeError] = useState('');
  const [quantityError, setQuantityError] = useState('');
  const [copiesError, setCopiesError] = useState('');
  const [barcodeRenderValid, setBarcodeRenderValid] = useState(false);
  const [issuedPayloads, setIssuedPayloads] = useState<string[] | null>(null);
  const [printSnapshot, setPrintSnapshot] = useState<LabelPrintSnapshot | null>(null);
  const [issuing, setIssuing] = useState(false);
  const [issueError, setIssueError] = useState('');
  const [printSuccess, setPrintSuccess] = useState(false);

  const mountedRef = useRef(true);
  const clientIdRef = useRef(clientId);
  const printActiveRef = useRef(printActive);
  const operationGenRef = useRef(0);
  const issuingLockRef = useRef(false);
  const activeIssuingOpRef = useRef<number | null>(null);
  const emissionIntentRef = useRef<TrackedIntent | null>(null);

  const cancelPendingIssuing = useCallback(() => {
    operationGenRef.current += 1;
    issuingLockRef.current = false;
    activeIssuingOpRef.current = null;
    emissionIntentRef.current = null;
    if (mountedRef.current) {
      setIssuing(false);
      setIssuedPayloads(null);
      setPrintSnapshot(null);
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      operationGenRef.current += 1;
      issuingLockRef.current = false;
      activeIssuingOpRef.current = null;
    };
  }, []);

  useEffect(() => {
    clientIdRef.current = clientId;
    cancelPendingIssuing();
  }, [clientId, cancelPendingIssuing]);

  useEffect(() => {
    printActiveRef.current = printActive;
    if (!printActive) {
      cancelPendingIssuing();
    }
  }, [printActive, cancelPendingIssuing]);

  const trimmedClientName = clientName.trim() || t('clients.common.no_information');
  const copies = clampLabelCopies(Number(copiesInput));

  const emissionFingerprint = useMemo(() => {
    const qty = Number.parseInt(quantity.trim(), 10);
    if (!Number.isFinite(qty)) return '';
    return buildLabelEmissionFingerprint(clientId.trim(), code.trim(), qty, copies);
  }, [clientId, code, quantity, copies]);

  useEffect(() => {
    if (!emissionFingerprint) return;
    const current = emissionIntentRef.current;
    if (current && current.fingerprint !== emissionFingerprint) {
      emissionIntentRef.current = null;
      if (mountedRef.current) {
        setIssuedPayloads(null);
        setPrintSnapshot(null);
      }
      operationGenRef.current += 1;
      issuingLockRef.current = false;
      activeIssuingOpRef.current = null;
      if (mountedRef.current) setIssuing(false);
    }
  }, [emissionFingerprint]);

  const handleBarcodeValidityChange = useCallback((valid: boolean) => {
    setBarcodeRenderValid(valid);
  }, []);

  const selectedSupplierName = useMemo(() => {
    if (manualSupplier) {
      const name = supplierNameManual.trim();
      return name ? name : null;
    }
    if (!supplierId) return null;
    return supplierOptions.find((s) => s.id === supplierId)?.name?.trim() ?? null;
  }, [manualSupplier, supplierId, supplierNameManual, supplierOptions]);

  const displaySheetData: LabelSheetData = useMemo(
    () => ({
      ...buildLabelGeneratorSheetData(
        trimmedClientName,
        selectedSupplierName,
        countedBy,
        code,
        quantity,
        lot,
        expiry,
        description,
        observations,
        copies
      ),
      issuedPayloads: printSnapshot?.sheetData.issuedPayloads ?? issuedPayloads,
    }),
    [
      trimmedClientName,
      selectedSupplierName,
      countedBy,
      code,
      quantity,
      lot,
      expiry,
      description,
      observations,
      copies,
      issuedPayloads,
      printSnapshot,
    ]
  );

  const barcodePayload = useMemo(
    () => tryBuildLabelBarcodePayload({ code, quantity }),
    [code, quantity]
  );

  const validate = useCallback((): boolean => {
    let valid = true;
    let nextCodeError = '';
    if (!code.trim()) {
      nextCodeError = t('clients.labels.validation_code_required');
    } else if (!isValidLabelCode(code)) {
      nextCodeError = t('clients.labels.validation_code_invalid');
    }

    let nextQuantityError = '';
    if (!quantity.trim()) {
      nextQuantityError = t('clients.labels.validation_quantity_required');
    } else if (!isValidLabelQuantity(quantity)) {
      nextQuantityError = t('clients.labels.validation_quantity_invalid');
    }

    let nextCopiesError = '';
    const parsedCopies = Number(copiesInput);
    if (!copiesInput.trim() || !Number.isFinite(parsedCopies)) {
      nextCopiesError = t('clients.labels.validation_copies');
      valid = false;
    } else if (parsedCopies < LABEL_COPIES_MIN || parsedCopies > LABEL_COPIES_MAX) {
      nextCopiesError = t('clients.labels.validation_copies');
      valid = false;
    }
    if (nextCodeError) valid = false;
    if (nextQuantityError) valid = false;
    if (!barcodePayload || !barcodeRenderValid) valid = false;
    setCodeError(nextCodeError);
    setQuantityError(nextQuantityError);
    setCopiesError(nextCopiesError);
    return valid;
  }, [barcodePayload, barcodeRenderValid, code, copiesInput, quantity, t]);

  const canPrint =
    Boolean(clientId.trim()) &&
    Boolean(barcodePayload) &&
    barcodeRenderValid &&
    copies >= LABEL_COPIES_MIN &&
    isValidLabelCode(code) &&
    isValidLabelQuantity(quantity);

  const canReprint = Boolean(printSnapshot && printActive && !issuing);

  const runBrowserPrint = useCallback((snapshot: LabelPrintSnapshot) => {
    if (!printActiveRef.current || !mountedRef.current) return;
    if (snapshot.operationId !== operationGenRef.current) return;
    const previousTitle = document.title;
    document.title = buildLabelPrintFilename({
      clientName: snapshot.sheetData.clientName,
      code: snapshot.sheetData.code,
      quantity: snapshot.sheetData.quantity,
    });
    let restored = false;
    const restoreTitle = () => {
      if (restored) return;
      restored = true;
      document.title = previousTitle;
      window.removeEventListener('afterprint', restoreTitle);
    };
    window.addEventListener('afterprint', restoreTitle, { once: true });
    window.print();
    window.setTimeout(restoreTitle, 1000);
    if (mountedRef.current) setPrintSuccess(true);
  }, []);

  const handleClear = useCallback(() => {
    setCountedBy('');
    setCode('');
    setQuantity('');
    setLot('');
    setExpiry('');
    setDescription('');
    setObservations('');
    setCopiesInput('1');
    setCodeError('');
    setQuantityError('');
    setCopiesError('');
    setBarcodeRenderValid(false);
    setIssueError('');
    setPrintSuccess(false);
    setSupplierNameManual('');
    cancelPendingIssuing();
  }, [cancelPendingIssuing]);

  const resetForClose = useCallback(() => {
    handleClear();
    setSupplierId(EMPTY_SUPPLIER_VALUE);
    setSupplierNameManual('');
  }, [handleClear]);

  const resolveEmissionIntent = useCallback(
    (mode: 'retry' | 'new'): TrackedIntent | null => {
      if (!emissionFingerprint) return null;
      const existing = emissionIntentRef.current;
      if (
        mode === 'retry' &&
        existing &&
        existing.fingerprint === emissionFingerprint &&
        existing.phase === 'pending'
      ) {
        return existing;
      }
      const intent: TrackedIntent = {
        ...createLabelEmissionIntent(emissionFingerprint, operationGenRef.current),
        phase: 'pending',
      };
      emissionIntentRef.current = intent;
      return intent;
    },
    [emissionFingerprint]
  );

  const handleReprint = useCallback(() => {
    if (!printSnapshot || !printActiveRef.current || issuingLockRef.current) return;
    if (printSnapshot.operationId !== operationGenRef.current) return;
    runBrowserPrint(printSnapshot);
  }, [printSnapshot, runBrowserPrint]);

  const handlePrint = useCallback(async () => {
    if (!validate() || !printActiveRef.current || !mountedRef.current) return;
    if (issuingLockRef.current) return;
    const operationId = operationGenRef.current;
    const requestClientId = clientIdRef.current.trim();
    if (!requestClientId) return;

    const forceNew = Boolean(printSnapshot);
    const intent = resolveEmissionIntent(forceNew ? 'new' : 'retry');
    if (!intent) return;

    issuingLockRef.current = true;
    activeIssuingOpRef.current = operationId;
    setIssuing(true);
    setIssueError('');
    setPrintSuccess(false);

    const qty = Number.parseInt(quantity.trim(), 10);
    const snapshotBase = buildLabelGeneratorSheetData(
      trimmedClientName,
      selectedSupplierName,
      countedBy,
      code.trim(),
      quantity.trim(),
      lot,
      expiry,
      description,
      observations,
      copies
    );

    try {
      const mintBody = {
        internal_code: code.trim(),
        quantity: qty,
        count: copies,
      };
      const minted = portalMint
        ? await issuePortalProductLabels(mintBody, { idempotencyKey: intent.idempotencyKey })
        : await issueProductLabels(requestClientId, mintBody, {
            idempotencyKey: intent.idempotencyKey,
          });

      if (
        !mountedRef.current ||
        operationId !== operationGenRef.current ||
        requestClientId !== clientIdRef.current.trim() ||
        !printActiveRef.current ||
        intent.operationId !== operationGenRef.current
      ) {
        return;
      }

      const payloads = minted.items.map((item) => item.payload);
      for (const payload of payloads) {
        const parsed = parseProductLabelPayload(payload);
        if (parsed.status !== 'VALID' || !parsed.labelId) {
          throw new Error(
            t('clients.labels.issue_failed', { defaultValue: 'No se pudieron emitir las etiquetas.' })
          );
        }
      }

      const frozenSheet: LabelSheetData = {
        ...snapshotBase,
        issuedPayloads: payloads,
      };
      const snapshot: LabelPrintSnapshot = { sheetData: frozenSheet, operationId };

      if (emissionIntentRef.current?.idempotencyKey === intent.idempotencyKey) {
        emissionIntentRef.current = { ...intent, phase: 'completed' };
      }

      flushSync(() => {
        setIssuedPayloads(payloads);
        setPrintSnapshot(snapshot);
      });

      runBrowserPrint(snapshot);
    } catch (error) {
      if (
        mountedRef.current &&
        operationId === operationGenRef.current &&
        printActiveRef.current
      ) {
        const detail = getApiErrorMessage(error, '');
        setIssueError(
          detail.trim()
            ? detail
            : t('clients.labels.issue_failed', {
                defaultValue: 'No se pudieron emitir las etiquetas.',
              })
        );
      }
    } finally {
      issuingLockRef.current = false;
      if (activeIssuingOpRef.current === operationId) {
        activeIssuingOpRef.current = null;
        if (mountedRef.current) setIssuing(false);
      }
    }
  }, [
    code,
    copies,
    countedBy,
    description,
    expiry,
    lot,
    observations,
    printSnapshot,
    quantity,
    resolveEmissionIntent,
    runBrowserPrint,
    selectedSupplierName,
    t,
    trimmedClientName,
    validate,
    portalMint,
  ]);

  const handleCopiesBlur = useCallback(() => {
    setCopiesInput(String(clampLabelCopies(Number(copiesInput))));
    if (copiesError) setCopiesError('');
  }, [copiesError, copiesInput]);

  const invalidateIssued = useCallback(() => {
    setIssuedPayloads(null);
    setPrintSnapshot(null);
    emissionIntentRef.current = null;
    operationGenRef.current += 1;
    issuingLockRef.current = false;
    activeIssuingOpRef.current = null;
    setIssuing(false);
  }, []);

  return {
    supplierId,
    setSupplierId,
    supplierNameManual,
    setSupplierNameManual,
    manualSupplier,
    emptySupplierValue: EMPTY_SUPPLIER_VALUE,
    countedBy,
    setCountedBy,
    code,
    setCode,
    quantity,
    setQuantity,
    lot,
    setLot,
    expiry,
    setExpiry,
    description,
    setDescription,
    observations,
    setObservations,
    copiesInput,
    setCopiesInput,
    codeError,
    quantityError,
    copiesError,
    issueError,
    issuing,
    printSuccess,
    trimmedClientName,
    sheetData: printSnapshot?.sheetData ?? displaySheetData,
    barcodePayload,
    canPrint,
    canReprint,
    handleBarcodeValidityChange,
    handleClear,
    resetForClose,
    handlePrint,
    handleReprint,
    handleCopiesBlur,
    invalidateIssued,
    showPrintPortal: printActive,
  };
}
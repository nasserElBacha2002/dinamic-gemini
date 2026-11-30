import { useTranslation } from 'react-i18next';
import {
  Alert,
  Box,
  FormHelperText,
  MenuItem,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import type { ClientSupplier } from '../../../api/types';
import LabelPrintSheet from './LabelPrintSheet';
import { isValidLabelCode, isValidLabelQuantity } from './labelBarcodePayload';
import { LABEL_COPIES_MAX, LABEL_COPIES_MIN } from './labelPrintUtils';
import type { useLabelGenerator } from './useLabelGenerator';

export type LabelGeneratorController = ReturnType<typeof useLabelGenerator>;

export interface LabelGeneratorPanelProps {
  controller: LabelGeneratorController;
  suppliers: ClientSupplier[];
  suppliersLoading?: boolean;
  hideClientField?: boolean;
  /** When true, supplier is a free-text field (label portal without Conteo suppliers). */
  manualSupplier?: boolean;
}

export default function LabelGeneratorPanel({
  controller,
  suppliers,
  suppliersLoading = false,
  hideClientField = false,
  manualSupplier = false,
}: LabelGeneratorPanelProps) {
  const { t } = useTranslation();
  const {
    supplierId,
    setSupplierId,
    supplierNameManual,
    setSupplierNameManual,
    emptySupplierValue,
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
    printSuccess,
    trimmedClientName,
    sheetData,
    barcodePayload,
    canPrint,
    handleBarcodeValidityChange,
    handleCopiesBlur,
    invalidateIssued,
  } = controller;

  return (
    <Box
      className="no-print"
      sx={{
        display: 'grid',
        gap: 3,
        gridTemplateColumns: { xs: '1fr', md: 'minmax(0, 1fr) minmax(0, 1fr)' },
      }}
    >
      <Stack spacing={2} component="form" noValidate onSubmit={(e) => e.preventDefault()}>
        {!hideClientField ? (
          <TextField
            label={t('clients.labels.field_client')}
            value={trimmedClientName}
            fullWidth
            size="small"
            InputProps={{ readOnly: true }}
          />
        ) : null}
        {manualSupplier ? (
          <TextField
            label={t('clients.labels.field_supplier')}
            value={supplierNameManual}
            onChange={(e) => setSupplierNameManual(e.target.value)}
            fullWidth
            size="small"
            helperText={t('labels_portal.supplier_manual_hint')}
          />
        ) : (
          <TextField
            select
            label={t('clients.labels.field_supplier')}
            value={supplierId}
            onChange={(e) => setSupplierId(e.target.value)}
            fullWidth
            size="small"
            disabled={suppliersLoading}
            helperText={suppliersLoading ? t('common.loading') : undefined}
          >
            <MenuItem value={emptySupplierValue}>{t('clients.labels.supplier_empty')}</MenuItem>
            {suppliers.map((supplier) => (
              <MenuItem key={supplier.id} value={supplier.id}>
                {supplier.name}
              </MenuItem>
            ))}
          </TextField>
        )}
        <TextField
          label={t('clients.labels.field_counted_by')}
          value={countedBy}
          onChange={(e) => setCountedBy(e.target.value)}
          fullWidth
          size="small"
        />
        <TextField
          label={t('clients.labels.field_code')}
          value={code}
          onChange={(e) => {
            setCode(e.target.value);
            invalidateIssued();
          }}
          required
          fullWidth
          size="small"
          error={Boolean(codeError)}
          helperText={codeError || undefined}
        />
        <TextField
          label={t('clients.labels.field_quantity')}
          value={quantity}
          onChange={(e) => {
            setQuantity(e.target.value);
            invalidateIssued();
          }}
          required
          fullWidth
          size="small"
          error={Boolean(quantityError)}
          helperText={quantityError || undefined}
        />
        <TextField
          label={t('clients.labels.field_lot')}
          value={lot}
          onChange={(e) => setLot(e.target.value)}
          fullWidth
          size="small"
        />
        <TextField
          label={t('clients.labels.field_expiry')}
          value={expiry}
          onChange={(e) => setExpiry(e.target.value)}
          fullWidth
          size="small"
          placeholder="MM/AAAA"
        />
        <TextField
          label={t('clients.labels.field_description')}
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          fullWidth
          size="small"
        />
        <TextField
          label={t('clients.labels.field_observations')}
          value={observations}
          onChange={(e) => setObservations(e.target.value)}
          fullWidth
          size="small"
          multiline
          minRows={2}
        />
        <TextField
          label={t('clients.labels.copies')}
          type="number"
          value={copiesInput}
          onChange={(e) => {
            setCopiesInput(e.target.value);
            invalidateIssued();
          }}
          onBlur={handleCopiesBlur}
          inputProps={{ min: LABEL_COPIES_MIN, max: LABEL_COPIES_MAX }}
          required
          fullWidth
          size="small"
          error={Boolean(copiesError)}
          helperText={copiesError || t('clients.labels.copies_hint')}
        />
      </Stack>

      <Box>
        <Typography variant="subtitle2" sx={{ mb: 1 }}>
          {t('clients.labels.preview')}
        </Typography>
        <Typography variant="caption" color="text.secondary" display="block" sx={{ mb: 1 }}>
          {t('clients.labels.print_a4_hint')}
        </Typography>
        <LabelPrintSheet
          data={sheetData}
          mode="preview"
          onBarcodeValidityChange={handleBarcodeValidityChange}
        />
        <FormHelperText sx={{ mt: 1 }}>{t('clients.labels.print_browser_hint')}</FormHelperText>
        {!code.trim() || !quantity.trim() ? (
          <FormHelperText sx={{ mt: 0.5 }} data-testid="barcode-preview-hint">
            {t('clients.labels.preview_requires_code_for_barcodes')}
          </FormHelperText>
        ) : null}
        {code.trim() &&
        quantity.trim() &&
        !barcodePayload &&
        isValidLabelCode(code) &&
        isValidLabelQuantity(quantity) ? (
          <FormHelperText sx={{ mt: 0.5 }} error data-testid="barcode-payload-error">
            {t('clients.labels.barcode_too_long')}
          </FormHelperText>
        ) : null}
        {issueError ? (
          <FormHelperText sx={{ mt: 0.5 }} error data-testid="label-issue-error">
            {issueError}
          </FormHelperText>
        ) : null}
        {printSuccess && !issueError ? (
          <Alert severity="success" sx={{ mt: 1 }} data-testid="label-print-success">
            {t('labels_portal.print_success')}
          </Alert>
        ) : null}
        {!canPrint ? (
          <FormHelperText sx={{ mt: 0.5 }}>{t('clients.labels.preview_requires_fields')}</FormHelperText>
        ) : null}
      </Box>
    </Box>
  );
}
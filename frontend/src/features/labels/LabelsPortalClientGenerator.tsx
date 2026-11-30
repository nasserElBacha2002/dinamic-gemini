import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { Box, Button, Stack } from '@mui/material';
import LabelGeneratorPanel from '../clients/components/LabelGeneratorPanel';
import { LabelPrintPortal } from '../clients/components/LabelPrintSheet';
import { useLabelGenerator } from '../clients/components/useLabelGenerator';
import type { ClientSupplier } from '../../api/types';

export interface LabelsPortalClientGeneratorProps {
  clientId: string;
  clientName: string;
  suppliers: ClientSupplier[];
  suppliersLoading: boolean;
  portalMint?: boolean;
}

export default function LabelsPortalClientGenerator({
  clientId,
  clientName,
  suppliers,
  suppliersLoading,
  portalMint = false,
}: LabelsPortalClientGeneratorProps) {
  const { t } = useTranslation();

  const supplierOptions = useMemo(
    () => suppliers.map((s) => ({ id: s.id, name: s.name })),
    [suppliers]
  );

  const controller = useLabelGenerator({
    clientId,
    clientName,
    supplierOptions,
    t,
    printActive: true,
    portalMint,
    manualSupplier: portalMint,
  });

  return (
  <Box>
    <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap sx={{ mb: 2 }}>
      <Button variant="outlined" onClick={controller.handleClear} disabled={controller.issuing}>
        {t('clients.labels.clear')}
      </Button>
      {controller.canReprint ? (
        <Button variant="outlined" onClick={() => controller.handleReprint()} disabled={controller.issuing}>
          {t('clients.labels.reprint', { defaultValue: 'Reimprimir' })}
        </Button>
      ) : null}
      <Button
        variant="contained"
        onClick={() => void controller.handlePrint()}
        disabled={!controller.canPrint || controller.issuing}
      >
        {controller.issuing
          ? t('common.loading', { defaultValue: 'Cargando…' })
          : t('clients.labels.print')}
      </Button>
    </Stack>
    <LabelGeneratorPanel
      controller={controller}
      suppliers={suppliers}
      suppliersLoading={suppliersLoading}
      hideClientField
      manualSupplier={portalMint}
    />
    {controller.showPrintPortal ? <LabelPrintPortal data={controller.sheetData} /> : null}
  </Box>
  );
}
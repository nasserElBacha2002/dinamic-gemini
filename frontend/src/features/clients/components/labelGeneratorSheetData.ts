import { clampLabelCopies, type LabelSheetData } from './labelPrintUtils';

export function buildLabelGeneratorSheetData(
  clientName: string,
  supplierName: string | null,
  countedBy: string,
  code: string,
  quantity: string,
  lot: string,
  expiry: string,
  description: string,
  observations: string,
  copies: number
): Omit<LabelSheetData, 'issuedPayloads'> {
  return {
    clientName: clientName.trim() || '—',
    supplierName: supplierName?.trim() ? supplierName.trim() : null,
    countedBy: countedBy.trim() || null,
    code: code.trim(),
    quantity: quantity.trim(),
    lot: lot.trim() || null,
    expiry: expiry.trim() || null,
    description: description.trim() || null,
    observations: observations.trim() || null,
    copies: clampLabelCopies(copies),
  };
}
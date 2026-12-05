# -*- coding: utf-8 -*-
"""End to end: a UBL (Peppol BIS 3) vendor bill file goes through Odoo's own
import and the module's hook sees each line."""
import base64

from odoo.tests import tagged
from odoo.addons.account.tests.common import AccountTestInvoicingCommon

UBL = """<?xml version="1.0" encoding="UTF-8"?>
<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
         xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
         xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">
  <cbc:CustomizationID>urn:cen.eu:en16931:2017#compliant#urn:fdc:peppol.eu:2017:poacc:billing:3.0</cbc:CustomizationID>
  <cbc:ProfileID>urn:fdc:peppol.eu:2017:poacc:billing:01:1.0</cbc:ProfileID>
  <cbc:ID>XB-FAC-0001</cbc:ID>
  <cbc:IssueDate>2026-11-30</cbc:IssueDate>
  <cbc:DueDate>2026-12-30</cbc:DueDate>
  <cbc:InvoiceTypeCode>380</cbc:InvoiceTypeCode>
  <cbc:DocumentCurrencyCode>%(currency)s</cbc:DocumentCurrencyCode>
  <cac:AccountingSupplierParty>
    <cac:Party>
      <cac:PartyName><cbc:Name>Proveedor UBL</cbc:Name></cac:PartyName>
      <cac:PartyTaxScheme>
        <cbc:CompanyID>BE0477472701</cbc:CompanyID>
        <cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme>
      </cac:PartyTaxScheme>
      <cac:PartyLegalEntity><cbc:RegistrationName>Proveedor UBL</cbc:RegistrationName></cac:PartyLegalEntity>
    </cac:Party>
  </cac:AccountingSupplierParty>
  <cac:AccountingCustomerParty>
    <cac:Party>
      <cac:PartyName><cbc:Name>%(company)s</cbc:Name></cac:PartyName>
      <cac:PartyLegalEntity><cbc:RegistrationName>%(company)s</cbc:RegistrationName></cac:PartyLegalEntity>
    </cac:Party>
  </cac:AccountingCustomerParty>
  <cac:LegalMonetaryTotal>
    <cbc:LineExtensionAmount currencyID="%(currency)s">30.00</cbc:LineExtensionAmount>
    <cbc:TaxExclusiveAmount currencyID="%(currency)s">30.00</cbc:TaxExclusiveAmount>
    <cbc:TaxInclusiveAmount currencyID="%(currency)s">30.00</cbc:TaxInclusiveAmount>
    <cbc:PayableAmount currencyID="%(currency)s">30.00</cbc:PayableAmount>
  </cac:LegalMonetaryTotal>
  <cac:InvoiceLine>
    <cbc:ID>1</cbc:ID>
    <cbc:InvoicedQuantity unitCode="C62">3</cbc:InvoicedQuantity>
    <cbc:LineExtensionAmount currencyID="%(currency)s">30.00</cbc:LineExtensionAmount>
    <cac:Item>
      <cbc:Name>Tornillo especial XB</cbc:Name>
      <cac:SellersItemIdentification><cbc:ID>TR-999</cbc:ID></cac:SellersItemIdentification>
    </cac:Item>
    <cac:Price><cbc:PriceAmount currencyID="%(currency)s">10.00</cbc:PriceAmount></cac:Price>
  </cac:InvoiceLine>
</Invoice>
"""


@tagged('post_install', '-at_install')
class TestUblImport(AccountTestInvoicingCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.vendor = cls.env['res.partner'].create({
            'name': "Proveedor UBL", 'vat': 'BE0477472701', 'is_company': True,
        })

    def _import(self):
        company = self.env.company
        xml = UBL % {'currency': company.currency_id.name, 'company': company.name}
        attachment = self.env['ir.attachment'].create({
            'name': 'factura_proveedor.xml',
            'raw': xml.encode(),
            'mimetype': 'application/xml',
        })
        journal = self.company_data['default_journal_purchase']
        return journal._create_document_from_attachment(attachment.ids)

    def test_import_proposes_unknown_item(self):
        self.env.company.write({'xb_vbp_mode': 'propose', 'xb_vbp_image_mode': 'off'})
        bill = self._import()
        self.assertEqual(bill.move_type, 'in_invoice')
        self.assertEqual(bill.partner_id, self.vendor)
        proposals = self.env['xb.bill.product.proposal'].search([('partner_id', '=', self.vendor.id)])
        self.assertEqual(len(proposals), 1, [bill.invoice_line_ids.mapped('name'), bill.message_ids.mapped('body')])
        self.assertEqual(proposals.vendor_code, 'TR-999')
        self.assertIn(bill, proposals.move_ids)

    def test_import_auto_creates_product(self):
        self.env.company.write({'xb_vbp_mode': 'auto', 'xb_vbp_image_mode': 'off'})
        bill = self._import()
        line = bill.invoice_line_ids[:1]
        self.assertTrue(line.product_id)
        self.assertEqual(line.product_id.name, 'Tornillo especial XB')
        seller = line.product_id.seller_ids.filtered(lambda s: s.partner_id == self.vendor)
        self.assertEqual(seller[:1].product_code, 'TR-999')

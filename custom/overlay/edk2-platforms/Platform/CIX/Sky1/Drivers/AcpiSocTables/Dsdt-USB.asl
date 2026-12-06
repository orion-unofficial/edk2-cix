/** @file

  Copyright 2024 Cix Technology Group Co., Ltd. All Rights Reserved.

  SPDX-License-Identifier: BSD-2-Clause-Patent

**/

#ifdef ENABLE_FIRMWARE_FIXES
// The generic Linux nodes describe the six verified Sky1 Cadence controllers.
#define CADENCE_XHCI_STREAM_CONTEXT \
  Name (_DSD, Package () { \
    ToUUID ("daffd814-6eba-4d8c-8a91-bc9bbf4aa301"), \
    Package () { Package () { "cdns,stream-context-quirk", One } } \
  })

Name (USDM, 0) /* USB device model: 0 = Linux/PNP0D10, 1 = CIX/CIXH203x */
Name (UGV0, USBC0_GENERIC_XHCI_VISIBLE) /* Generic Linux xHCI visibility: USBC0 */
Name (UGV1, USBC1_GENERIC_XHCI_VISIBLE) /* Generic Linux xHCI visibility: USBC1 */
Name (UGV2, USBC2_GENERIC_XHCI_VISIBLE) /* Generic Linux xHCI visibility: USBC2 */
Name (UGV3, USBC3_GENERIC_XHCI_VISIBLE) /* Generic Linux xHCI visibility: USBC3 */
#define USB_GENERIC_DEVICE_STA(VisibleExpr, PresentExpr) \
  If (LNotEqual (USDM, 1)) { \
    If ((VisibleExpr) && (PresentExpr)) { \
      Return (0xF) \
    } \
  } \
  Return (0x0)
#else
#define CADENCE_XHCI_STREAM_CONTEXT
#define USB_GENERIC_DEVICE_STA(VisibleExpr, PresentExpr) \
  If (PresentExpr) { \
    Return (0xF) \
  } \
  Return (0x0)
#endif

Device (XHC0)
{
  Name (_HID, "PNP0D10")
  Name (_UID, 0x00)
  Name (_CCA, 0x00)

  CADENCE_XHCI_STREAM_CONTEXT

  Method (_STA)
  {
    USB_GENERIC_DEVICE_STA (UGV0, \_SB.GETV(ARV_USB3_TYPEC_DRD_ENABLE_OFFSET) && (\_SB.GETV(ARV_USB3_TYPEC_DRD_ROLE_OFFSET)==0))
  }

  Method(_CRS, 0x0, Serialized) {
    Return (ResourceTemplate () {
      Memory32Fixed(ReadWrite, USB_XHCI_TYPEC_DRD_CONTROLLER_BASE, USB_XHCI_TYPEC_DRD_CONTROLLER_SIZE)
      Interrupt(ResourceConsumer, Level, ActiveHigh, Exclusive) {USB3_TYPEC_U3_TYPEC_DRD_IRQ_INTERRUPT_ID}
    })
  }
}

Device (XHC1)
{
  Name (_HID, "PNP0D10")
  Name (_UID, 0x01)
  Name (_CCA, 0x00)

  CADENCE_XHCI_STREAM_CONTEXT

  Method (_STA)
  {
    USB_GENERIC_DEVICE_STA (UGV1, \_SB.GETV(ARV_USB3_TYPEC_HOST0_ENABLE_OFFSET))
  }

  Method(_CRS, 0x0, Serialized) {
    Return (ResourceTemplate () {
      Memory32Fixed(ReadWrite, USB_XHCI_TYPEC_HOST0_CONTROLLER_BASE, USB_XHCI_TYPEC_HOST0_CONTROLLER_SIZE)
      Interrupt(ResourceConsumer, Level, ActiveHigh, Exclusive) {USB3_TYPEC_HOST0_U3_TYPEC_HOST0_IRQ_INTERRUPT_ID}
    })
  }
}

Device (XHC2)
{
  Name (_HID, "PNP0D10")
  Name (_UID, 0x02)
  Name (_CCA, 0x00)

  CADENCE_XHCI_STREAM_CONTEXT

  Method (_STA)
  {
    USB_GENERIC_DEVICE_STA (UGV2, \_SB.GETV(ARV_USB3_TYPEC_HOST1_ENABLE_OFFSET))
  }

  Method(_CRS, 0x0, Serialized) {
    Return (ResourceTemplate () {
      Memory32Fixed(ReadWrite, USB_XHCI_TYPEC_HOST1_CONTROLLER_BASE, USB_XHCI_TYPEC_HOST1_CONTROLLER_SIZE)
      Interrupt(ResourceConsumer, Level, ActiveHigh, Exclusive) {USB3_TYPEC_HOST1_U3_TYPEC_HOST1_IRQ_INTERRUPT_ID}
    })
  }
}

Device (XHC3)
{
  Name (_HID, "PNP0D10")
  Name (_UID, 0x03)
  Name (_CCA, 0x00)

  CADENCE_XHCI_STREAM_CONTEXT

  Method (_STA)
  {
    USB_GENERIC_DEVICE_STA (UGV3, \_SB.GETV(ARV_USB3_TYPEC_HOST2_ENABLE_OFFSET))
  }

  Method(_CRS, 0x0, Serialized) {
    Return (ResourceTemplate () {
      Memory32Fixed(ReadWrite, USB_XHCI_TYPEC_HOST2_CONTROLLER_BASE, USB_XHCI_TYPEC_HOST2_CONTROLLER_SIZE)
      Interrupt(ResourceConsumer, Level, ActiveHigh, Exclusive) {USB3_TYPEC_HOST2_U3_TYPEC_HOST2_IRQ_INTERRUPT_ID}
    })
  }
}


Device (XHC4)
{
  Name (_HID, "PNP0D10")
  Name (_UID, 0x04)
  Name (_CCA, 0x00)

  CADENCE_XHCI_STREAM_CONTEXT

  Method (_STA)
  {
    USB_GENERIC_DEVICE_STA (USBA4_GENERIC_XHCI_VISIBLE, \_SB.GETV(ARV_USB3_TYPEA_DRD0_ENABLE_OFFSET) && (\_SB.GETV(ARV_USB3_TYPEA_DRD0_ROLE_OFFSET)==0))
  }

  Method(_CRS, 0x0, Serialized) {
    Return (ResourceTemplate () {
      Memory32Fixed(ReadWrite, USB_XHCI_TYPEA_DRD0_CONTROLLER_BASE, USB_XHCI_TYPEA_DRD0_CONTROLLER_SIZE)
      Interrupt(ResourceConsumer, Level, ActiveHigh, Exclusive) {USB3_TYPEA_CTL0_U3_TYPEA_CTL0_IRQ_INTERRUPT_ID}
    })
  }
}

Device (XHC5)
{
  Name (_HID, "PNP0D10")
  Name (_UID, 0x05)
  Name (_CCA, 0x00)

  CADENCE_XHCI_STREAM_CONTEXT

  Method (_STA)
  {
    USB_GENERIC_DEVICE_STA (USBA5_GENERIC_XHCI_VISIBLE, \_SB.GETV(ARV_USB3_TYPEA_DRD1_ENABLE_OFFSET) && (\_SB.GETV(ARV_USB3_TYPEA_DRD1_ROLE_OFFSET)==0))
  }

  Method(_CRS, 0x0, Serialized) {
    Return (ResourceTemplate () {
      Memory32Fixed(ReadWrite, USB_XHCI_TYPEA_DRD1_CONTROLLER_BASE, USB_XHCI_TYPEA_DRD1_CONTROLLER_SIZE)
      Interrupt(ResourceConsumer, Level, ActiveHigh, Exclusive) {USB3_TYPEA_CTL1_U3_TYPEA_CTL1_IRQ_INTERRUPT_ID}
    })
  }
}

Device (USB0)
{
  Name (_HID, "PNP0D10")
  Name (_UID, 0x06)
  Name (_CCA, 0x00)

  Method (_STA)
  {
    USB_GENERIC_DEVICE_STA (USBH6_GENERIC_XHCI_VISIBLE, \_SB.GETV(ARV_USB2_HOST0_ENABLE_OFFSET))
  }

  Method(_CRS, 0x0, Serialized) {
    Return (ResourceTemplate () {
      Memory32Fixed(ReadWrite, USB_EHCI_HOST0_CONTROLLER_BASE, USB_EHCI_HOST0_CONTROLLER_SIZE)
      Interrupt(ResourceConsumer, Level, ActiveHigh, Exclusive) {USB2_HOST0_U2_HOST0_IRQ_INTERRUPT_ID}
    })
  }
}

Device (USB1)
{
  Name (_HID, "PNP0D10")
  Name (_UID, 0x07)
  Name (_CCA, 0x00)

  Method (_STA)
  {
    USB_GENERIC_DEVICE_STA (USBH7_GENERIC_XHCI_VISIBLE, \_SB.GETV(ARV_USB2_HOST1_ENABLE_OFFSET))
  }

  Method(_CRS, 0x0, Serialized) {
    Return (ResourceTemplate () {
      Memory32Fixed(ReadWrite, USB_EHCI_HOST1_CONTROLLER_BASE, USB_EHCI_HOST1_CONTROLLER_SIZE)
      Interrupt(ResourceConsumer, Level, ActiveHigh, Exclusive) {USB2_HOST1_U2_HOST1_IRQ_INTERRUPT_ID}
    })
  }
}

Device (USB2)
{
  Name (_HID, "PNP0D10")
  Name (_UID, 0x08)
  Name (_CCA, 0x00)

  Method (_STA)
  {
    USB_GENERIC_DEVICE_STA (USBH8_GENERIC_XHCI_VISIBLE, \_SB.GETV(ARV_USB2_HOST2_ENABLE_OFFSET))
  }

  Method(_CRS, 0x0, Serialized) {
    Return (ResourceTemplate () {
      Memory32Fixed(ReadWrite, USB_EHCI_HOST2_CONTROLLER_BASE, USB_EHCI_HOST2_CONTROLLER_SIZE)
      Interrupt(ResourceConsumer, Level, ActiveHigh, Exclusive) {USB2_HOST2_U2_HOST2_IRQ_INTERRUPT_ID}
    })
  }
}

Device (USB3)
{
  Name (_HID, "PNP0D10")
  Name (_UID, 0x09)
  Name (_CCA, 0x00)

  Method (_STA)
  {
    USB_GENERIC_DEVICE_STA (USBH9_GENERIC_XHCI_VISIBLE, \_SB.GETV(ARV_USB2_HOST3_ENABLE_OFFSET))
  }

  Method(_CRS, 0x0, Serialized) {
    Return (ResourceTemplate () {
      Memory32Fixed(ReadWrite, USB_EHCI_HOST3_CONTROLLER_BASE, USB_EHCI_HOST3_CONTROLLER_SIZE)
      Interrupt(ResourceConsumer, Level, ActiveHigh, Exclusive) {USB2_HOST3_U2_HOST3_IRQ_INTERRUPT_ID}
    })
  }
}

#undef CADENCE_XHCI_STREAM_CONTEXT

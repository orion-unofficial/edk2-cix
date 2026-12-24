# Shared by the public wrapper and standalone Orion source checkouts.
TF_A ?= auto
FIRMWARE_NETWORK ?= auto
RTL8126_UNDI ?= auto
RTL8126_DRIVER ?= auto
ENABLE_INLINE_ECC ?= auto
X86_OPROM_EMULATOR ?= auto
ENABLE_EXT4 ?= false
ENABLE_DEVICETREE ?= true

# Keep the default fast path free of extra processes. Pass only canonical
# values to sub-makes, file names, recipes and EDK2 command-line defines.
orion_lower = $(shell printf '%s' '$(subst ','"'"',$(strip $(1)))' | LC_ALL=C tr A-Z a-z)
orion_choice = $(if $(filter 1 true yes on,$1),on,$(if $(filter 0 false no off,$1),off,$(if $(filter auto $3,$1),$1,$(error $2 must be auto, on, off$(if $3, or $3)))))
orion_option = $(if $(filter 1,$(words $($1))),$(if $(filter auto,$($1)),auto,$(call orion_choice,$(call orion_lower,$($1)),$1,$2)),$(error $1 expects one selection))
# A bundle and an independent replacement cannot both own the trusted FIP.
override ORION_TFA := $(strip $(TF_A))
ifneq ($(words $(ORION_TFA)),1)
$(error TF_A expects one of auto, vendor or unofficial)
endif
ifeq ($(filter auto vendor unofficial,$(ORION_TFA)),)
$(error TF_A expects auto, vendor or unofficial)
endif
ifneq ($(ORION_TFA),auto)
ifneq ($(strip $(CIX_RELEASE)),)
$(error CIX_RELEASE selects a complete bundle and requires TF_A=auto)
endif
ifneq ($(or $(ARTEFACT_MODE),custom),custom)
$(error Explicit TF_A requires ARTEFACT_MODE=custom)
endif
endif
override ORION_TFA_LOG := off
ifneq ($(strip $(ENABLE_TF_A_FIXES)),)
ifeq ($(ORION_TFA),unofficial)
override ORION_TFA_LOG := $(call orion_option,ENABLE_TF_A_FIXES)
ifeq ($(ORION_TFA_LOG),auto)
$(error ENABLE_TF_A_FIXES expects a boolean)
endif
endif
endif
override ORION_NET := $(call orion_option,FIRMWARE_NETWORK,no-boot)
override ORION_UNDI := $(call orion_option,RTL8126_UNDI)
override ORION_DRIVER := $(strip $(RTL8126_DRIVER))
override ORION_ECC := $(strip $(ENABLE_INLINE_ECC))
ifneq ($(words $(ORION_DRIVER)),1)
$(error RTL8126_DRIVER expects auto, undi, snp or off)
endif
ifeq ($(filter auto undi snp off,$(ORION_DRIVER)),)
$(error RTL8126_DRIVER expects auto, undi, snp or off)
endif
ifneq ($(words $(ORION_ECC)),1)
$(error ENABLE_INLINE_ECC expects auto, false or true)
endif
ifeq ($(filter auto false true,$(ORION_ECC)),)
$(error ENABLE_INLINE_ECC expects auto, false or true)
endif
ifneq ($(ORION_ECC),auto)
ifneq ($(strip $(CIX_RELEASE)$(filter unofficial,$(ORION_TFA))),)
$(error Explicit Inline ECC requires vendor early and trusted firmware)
endif
endif
ifneq ($(ORION_DRIVER),auto)
override ORION_DRIVER_UNDI := $(if $(filter undi,$(ORION_DRIVER)),on,off)
ifeq ($(filter auto $(ORION_DRIVER_UNDI),$(ORION_UNDI)),)
$(error RTL8126_DRIVER contradicts RTL8126_UNDI)
endif
override ORION_UNDI := $(ORION_DRIVER_UNDI)
ifeq ($(ORION_NET):$(ORION_DRIVER),off:snp)
$(error RTL8126_DRIVER=snp requires firmware networking)
endif
endif
override ORION_X86 := $(call orion_option,X86_OPROM_EMULATOR)
ifeq ($(ORION_NET):$(ORION_UNDI),off:on)
$(error RTL8126_UNDI=on requires firmware networking)
endif

override ORION_EXT4 := false
ifneq ($(ENABLE_EXT4),false)
override ORION_EXT4_CHOICE := $(call orion_option,ENABLE_EXT4)
ifeq ($(ORION_EXT4_CHOICE),auto)
$(error ENABLE_EXT4 expects true or false)
endif
override ORION_EXT4 := $(if $(filter on,$(ORION_EXT4_CHOICE)),true,false)
endif
ifeq ($(ORION_EXT4),true)
ifneq ($(or $(ARTEFACT_MODE),custom),custom)
$(error ENABLE_EXT4=true requires ARTEFACT_MODE=custom)
endif
endif

override ORION_DT := $(strip $(ENABLE_DEVICETREE))
ifneq ($(ORION_DT),true)
ifneq ($(ORION_DT),false)
$(error ENABLE_DEVICETREE expects true or false)
endif
ifneq ($(or $(ARTEFACT_MODE),custom),custom)
$(error ENABLE_DEVICETREE=false requires ARTEFACT_MODE=custom)
endif
endif

override ORION_FULL_ONLY := $(strip $(filter unofficial,$(ORION_TFA)) $(filter-out auto,$(ORION_ECC)))
override ORION_OPTION_ARGS := TF_A=$(ORION_TFA) $(if $(filter unofficial,$(ORION_TFA)),ENABLE_TF_A_FIXES=$(ORION_TFA_LOG)) FIRMWARE_NETWORK=$(ORION_NET) RTL8126_UNDI=$(ORION_UNDI) X86_OPROM_EMULATOR=$(ORION_X86) ENABLE_EXT4=$(ORION_EXT4) ENABLE_DEVICETREE=$(ORION_DT) RTL8126_DRIVER=$(ORION_DRIVER) ENABLE_INLINE_ECC=$(ORION_ECC)
override ORION_OPTION_SUFFIX := $(if $(filter-out auto,$(ORION_NET)),+network_$(ORION_NET))$(if $(filter-out auto,$(ORION_UNDI)),+undi_$(ORION_UNDI))$(if $(filter-out auto,$(ORION_X86)),+x86_$(ORION_X86))$(if $(filter true,$(ORION_EXT4)),+ext4)$(if $(filter false,$(ORION_DT)),+acpi_only)$(if $(filter-out auto,$(ORION_DRIVER)),+rtl8126_$(ORION_DRIVER))$(if $(filter-out auto,$(ORION_ECC)),+inline_ecc_$(ORION_ECC))$(if $(filter-out auto,$(ORION_TFA)),+tf_a_$(ORION_TFA))$(if $(filter on,$(ORION_TFA_LOG)),+tf_a_fixes)
ifneq ($(ORION_OPTION_SUFFIX),)
ifneq ($(or $(ARTEFACT_MODE),custom),custom)
$(error Firmware networking and Option ROM selections require ARTEFACT_MODE=custom)
endif
endif

override ORION_NET_DEFINE := $(if $(filter no-boot,$(ORION_NET)),NO_BOOT,$(if $(filter off,$(ORION_NET)),OFF,$(if $(filter on,$(ORION_NET)),ON,AUTO)))
override ORION_UNDI_DEFINE := $(if $(filter on,$(ORION_UNDI)),TRUE,$(if $(filter off,$(ORION_UNDI)),FALSE,AUTO))
# Resolve for each actual target in a multi-board raw build.
override orion_x86_define = $(if $(filter auto,$(ORION_X86)),$(if $(filter O6,$1),TRUE,FALSE),$(if $(filter on,$(ORION_X86)),TRUE,FALSE))

# Maintained native StandaloneMM selection policy.
STMM ?= vendor
STMM_SERVICES ?= vendor
ifneq ($(words $(strip $(STMM_SERVICES))),1)
$(error STMM_SERVICES supports vendor or source)
endif
ifeq ($(filter vendor source,$(strip $(STMM_SERVICES))),)
$(error STMM_SERVICES supports vendor or source)
endif
ifeq ($(strip $(STMM_SERVICES)),source)
ifneq ($(strip $(STMM)),unofficial)
$(error STMM_SERVICES=source requires STMM=unofficial)
endif
ifeq ($(wildcard $(STMM_FEATURE_ROOT)/src/cix-v1.2/stmm-unofficial/CixStandaloneMmPkg/SourceServices/Sky1StandaloneMm.dec),)
$(error STMM_SERVICES=source requires the rendered source services)
endif
endif
ifneq ($(words $(strip $(STMM))),1)
$(error STMM supports vendor or unofficial)
endif
ifeq ($(filter vendor unofficial,$(strip $(STMM))),)
$(error STMM supports vendor or unofficial)
endif
ifeq ($(strip $(STMM)),unofficial)
ifneq ($(strip $(CIX_RELEASE)),unofficial)
$(error STMM=unofficial requires CIX_RELEASE=unofficial)
endif
ifneq ($(or $(FIRMWARE_BOARD),O6):$(or $(FIRMWARE_TARGET),RELEASE),O6:RELEASE)
$(error STMM=unofficial supports O6 RELEASE only)
endif
endif
ifneq ($(strip $(CIX_RELEASE)),)
ifeq ($(filter 1.2 v1.2 V1.2 unofficial,$(strip $(CIX_RELEASE))),)
$(error CIX_RELEASE supports 1.2 or unofficial)
endif
ifneq ($(or $(ARTEFACT_MODE),custom),custom)
$(error CIX_RELEASE requires ARTEFACT_MODE=custom)
endif
endif

ifeq ($(strip $(STMM)),unofficial)
ifeq ($(and $(wildcard $(STMM_FEATURE_ROOT)/src/cix-v1.2/stmm-unofficial/CixStandaloneMmPkg/CixStandaloneMm.dsc),$(wildcard $(STMM_FEATURE_ROOT)/src/cix-v1.2/stmm-unofficial/CixStandaloneMmPkg/BuildRule202611.template)),)
$(error STMM=unofficial requires the rendered stmm-unofficial component)
endif
ifeq ($(wildcard $(STMM_FEATURE_ROOT)/src/cix-v1.2/stmm-unofficial/ArmPkg/Include/IndustryStandard/ArmFfaBootInfo.h)$(wildcard $(STMM_FEATURE_ROOT)/src/cix-v1.2/stmm-unofficial/MdePkg/Include/IndustryStandard/ArmFfaBootInfo.h),)
$(error STMM=unofficial requires the rendered modern secure-world component with FF-A boot information)
endif
endif


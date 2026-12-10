# Standalone TWRP product; shares the SP02 device overlay with OrangeFox.
$(call inherit-product, device/infinix/X6873/device.mk)
$(call inherit-product, vendor/twrp/config/common.mk)
$(call inherit-product, device/infinix/X6873/twrp.mk)

PRODUCT_DEVICE := X6873
PRODUCT_NAME := twrp_X6873
PRODUCT_BRAND := INFINIX
PRODUCT_MODEL := Infinix GT 30 Pro
PRODUCT_MANUFACTURER := Infinix

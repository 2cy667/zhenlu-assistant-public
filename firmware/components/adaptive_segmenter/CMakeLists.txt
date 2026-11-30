# ESP-IDF component for the adaptive speech segment manager.
idf_component_register(
    SRCS "segment_manager.c"
    INCLUDE_DIRS "include"
    REQUIRES esp-sr
    PRIV_REQUIRES heap log
)

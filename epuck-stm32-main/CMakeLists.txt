cmake_minimum_required(VERSION 3.22)

#
# This file is generated only once,
# and is not re-generated if converter is called multiple times.
#
# User is free to modify the file as much as necessary
#

# Setup compiler settings
set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS ON)


# Define the build type
if(NOT CMAKE_BUILD_TYPE)
    set(CMAKE_BUILD_TYPE "Debug")
endif()

# Set the project name
set(CMAKE_PROJECT_NAME EPuck_STM32)

# Enable compile command to ease indexing with e.g. clangd
set(CMAKE_EXPORT_COMPILE_COMMANDS TRUE)

# Core project settings
project(${CMAKE_PROJECT_NAME})
message("Build type: " ${CMAKE_BUILD_TYPE})

set(UWB_BOARD_ID "2" CACHE STRING "UWB board identifier")
set(UWB_BOARD_ROLE "RX" CACHE STRING "UWB board role: TX or RX")
string(TOUPPER "${UWB_BOARD_ROLE}" UWB_BOARD_ROLE)
if(NOT UWB_BOARD_ROLE STREQUAL "TX" AND NOT UWB_BOARD_ROLE STREQUAL "RX")
    message(FATAL_ERROR "UWB_BOARD_ROLE must be TX or RX")
endif()
message("UWB board: id=${UWB_BOARD_ID}, role=${UWB_BOARD_ROLE}")

# Enable CMake support for ASM and C languages
enable_language(C ASM)

# Create an executable object type
add_executable(${CMAKE_PROJECT_NAME})

# Add STM32CubeMX generated sources
add_subdirectory(cmake/stm32cubemx)

# Link directories setup
target_link_directories(${CMAKE_PROJECT_NAME} PRIVATE
    # Add user defined library search paths
)

file(GLOB QORVO_DRIVER_SOURCES
    ThirdParty/qorvo_dw3/driver/*.c
)

file(GLOB QORVO_DW3000_SOURCES
    ThirdParty/qorvo_dw3/driver/dw3000/*.c
)

file(GLOB QORVO_PLATFORM_SOURCES CONFIGURE_DEPENDS
    ThirdParty/qorvo_dw3/platform/*.c
)

# Add sources to executable
target_sources(${CMAKE_PROJECT_NAME} PRIVATE
    # Add user sources here
    Core/Src/dwm3000_port.c
    ${QORVO_DRIVER_SOURCES}
    ${QORVO_DW3000_SOURCES}
    ${QORVO_PLATFORM_SOURCES}
    ThirdParty/qorvo_dw3/driver/lib/qmath/src/qmath.c
)

# Add include paths
target_include_directories(${CMAKE_PROJECT_NAME} PRIVATE
    # Add user defined include paths
    ThirdParty/qorvo_dw3/platform
    ThirdParty/qorvo_dw3/driver
    ThirdParty/qorvo_dw3/driver/dw3000
    ThirdParty/qorvo_dw3/driver/lib/qmath/include
)

# Firmware build id reported in every control ACK: git revision (+ "-dirty" with uncommitted
# changes) and the configure time, so two builds of the same dirty tree still differ.
execute_process(
    COMMAND git describe --always --dirty --abbrev=8
    WORKING_DIRECTORY ${CMAKE_SOURCE_DIR}
    OUTPUT_VARIABLE QORVO_GIT_REV
    OUTPUT_STRIP_TRAILING_WHITESPACE
    ERROR_QUIET
)
if(NOT QORVO_GIT_REV)
    set(QORVO_GIT_REV "nogit")
endif()
string(TIMESTAMP QORVO_BUILD_TIME "%y%m%d%H%M" UTC)
set(QORVO_FW_BUILD "${QORVO_GIT_REV}@${QORVO_BUILD_TIME}")

# Add project symbols (macros)
target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE
    UWB_BOARD_ID=${UWB_BOARD_ID}
    UWB_BOARD_ROLE_${UWB_BOARD_ROLE}=1
    QORVO_FW_BUILD=\"${QORVO_FW_BUILD}\"
)

# Remove wrong libob.a library dependency when using cpp files
list(REMOVE_ITEM CMAKE_C_IMPLICIT_LINK_LIBRARIES ob)

# Add linked libraries
target_link_libraries(${CMAKE_PROJECT_NAME}
    stm32cubemx

    # Add user defined libraries
)

# Enable float support in printf
target_link_options(${CMAKE_PROJECT_NAME} PRIVATE -u _printf_float)
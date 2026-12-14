# Copyright (c) 2026 Daniel Hahn, All Rights Reserved
#
# ESP-IDF test firmware for the OpenOCD HIL tests. Build outside the sources:
#   idf.py -C tests/hil/firmware -B gitignore-dir/hil/build_esp32c6 \
#     -D SDKCONFIG=$PWD/gitignore-dir/hil/build_esp32c6/sdkconfig \
#     -D IDF_TARGET=esp32c6 build

cmake_minimum_required(VERSION 3.16)
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(faultsmith_hil)

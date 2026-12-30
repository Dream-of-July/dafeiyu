# Build-time only. The decoder runs offline and ships with no additional DLLs.
# Pinned past 2.5.4 because 2.5.4 has a heap buffer overflow in opj_j2k_read_sod and no newer release exists yet.
cmake_minimum_required(VERSION 3.21)
set(OPENJPEG_COMMIT 919663142e549b1f339da4ad12949da85e91e1d9)
file(DOWNLOAD "https://codeload.github.com/uclouvain/openjpeg/tar.gz/${OPENJPEG_COMMIT}"
     openjpeg.tar.gz TLS_VERIFY ON TIMEOUT 60
     EXPECTED_HASH SHA256=b4392bd78ab48b896fc64373ecfcdb3d4aad5bea564cefe63b24b592ba172373)
file(REMOVE_RECURSE "openjpeg-${OPENJPEG_COMMIT}" openjpeg)
file(ARCHIVE_EXTRACT INPUT openjpeg.tar.gz)
file(RENAME "openjpeg-${OPENJPEG_COMMIT}" openjpeg)
execute_process(COMMAND "${CMAKE_COMMAND}" -S openjpeg -B opj -G "NMake Makefiles"
                -DCMAKE_BUILD_TYPE=Release -DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded
                -DBUILD_SHARED_LIBS=OFF -DBUILD_CODEC=OFF
                COMMAND_ERROR_IS_FATAL ANY)
execute_process(COMMAND "${CMAKE_COMMAND}" --build opj --target openjp2 COMMAND_ERROR_IS_FATAL ANY)

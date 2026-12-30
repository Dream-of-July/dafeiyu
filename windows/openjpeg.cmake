# Build-time only. The decoder runs offline and ships with no additional DLLs.
cmake_minimum_required(VERSION 3.21)
file(DOWNLOAD "https://codeload.github.com/uclouvain/openjpeg/tar.gz/refs/tags/v2.5.4"
     openjpeg.tar.gz TLS_VERIFY ON TIMEOUT 60
     EXPECTED_HASH SHA256=a695fbe19c0165f295a8531b1e4e855cd94d0875d2f88ec4b61080677e27188a)
file(ARCHIVE_EXTRACT INPUT openjpeg.tar.gz)
execute_process(COMMAND "${CMAKE_COMMAND}" -S openjpeg-2.5.4 -B opj -G "NMake Makefiles"
                -DCMAKE_BUILD_TYPE=Release -DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded
                -DBUILD_SHARED_LIBS=OFF -DBUILD_CODEC=OFF
                COMMAND_ERROR_IS_FATAL ANY)
execute_process(COMMAND "${CMAKE_COMMAND}" --build opj --target openjp2 COMMAND_ERROR_IS_FATAL ANY)

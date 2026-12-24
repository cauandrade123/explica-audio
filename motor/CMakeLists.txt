# Builds explica-voz: one program with the voice engine (ZONOS3-Mini on ggml, CPU only) and an MP3 encoder (LAME).
# The two projects are downloaded at the exact versions below; nothing of theirs is copied into this repository.
#
#   cmake -S motor -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build -j
cmake_minimum_required(VERSION 3.19)
set(CMAKE_OSX_DEPLOYMENT_TARGET 13.0 CACHE STRING "")       # the oldest macOS it runs on
project(explica-voz C CXX)

set(CMAKE_C_STANDARD 11)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if (NOT CMAKE_BUILD_TYPE)
    set(CMAKE_BUILD_TYPE Release CACHE STRING "" FORCE)
endif()

include(FetchContent)
FetchContent_Declare(zonos3
    GIT_REPOSITORY https://github.com/Zyphra/ZONOS3-Mini
    GIT_TAG afa8e4b23138a195817116ac0ae2dc572f5e0131
    GIT_SUBMODULES servers/ggml/ggml
    SOURCE_SUBDIR only-the-sources)      # their CMakeLists.txt also builds a server, which is not needed here
FetchContent_Declare(lame
    GIT_REPOSITORY https://github.com/lameproject/lame
    GIT_TAG 1f5cc9487284d5950343aa5d4f70de433468070a
    SOURCE_SUBDIR only-the-sources)
FetchContent_MakeAvailable(zonos3 lame)
set(ENGINE ${zonos3_SOURCE_DIR}/servers/ggml)

# The decoder's source needs one operation that they add to ggml with a patch. Their other patches are for graphics cards.
find_package(Git REQUIRED)
set(PATCH ${ENGINE}/patches/metal-conv1d-implicit.patch)
execute_process(COMMAND ${GIT_EXECUTABLE} -C ${ENGINE}/ggml apply --reverse --check ${PATCH} RESULT_VARIABLE missing ERROR_QUIET)
if (missing)
    execute_process(COMMAND ${GIT_EXECUTABLE} -C ${ENGINE}/ggml apply ${PATCH} COMMAND_ERROR_IS_FATAL ANY)
endif()

# The same sources always give the same file: no folder names and no build time inside.
if (NOT MSVC)
    foreach (folder ${zonos3_SOURCE_DIR}=zonos3 ${lame_SOURCE_DIR}=lame ${CMAKE_CURRENT_SOURCE_DIR}=motor ${CMAKE_CURRENT_BINARY_DIR}=build)
        add_compile_options(-ffile-prefix-map=${folder})
    endforeach()
endif()
if (MINGW)
    add_link_options(-Wl,--no-insert-timestamp)
endif()

# ---- ggml: CPU only, one binary for every PC with AVX2 (2013 and later) and every Apple Silicon Mac ----
set(BUILD_SHARED_LIBS OFF CACHE BOOL "" FORCE)
set(GGML_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(GGML_BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
set(GGML_NATIVE OFF CACHE BOOL "" FORCE)
set(GGML_OPENMP OFF CACHE BOOL "" FORCE)
set(GGML_METAL OFF CACHE BOOL "" FORCE)
set(GGML_BLAS OFF CACHE BOOL "" FORCE)
set(GGML_ACCELERATE OFF CACHE BOOL "" FORCE)
if (CMAKE_SYSTEM_PROCESSOR MATCHES "x86_64|AMD64|amd64")
    foreach (feature AVX AVX2 FMA F16C BMI2)
        set(GGML_${feature} ON CACHE BOOL "" FORCE)
    endforeach()
endif()
add_subdirectory(${ENGINE}/ggml ggml EXCLUDE_FROM_ALL)
if (MINGW)
    target_compile_options(ggml-cpu PRIVATE -include ${CMAKE_CURRENT_SOURCE_DIR}/mingw-extras.h)
endif()

# ---- LAME: only the encoder ----
file(GLOB LAME_SOURCES ${lame_SOURCE_DIR}/libmp3lame/*.c)
add_library(mp3 STATIC ${LAME_SOURCES})
target_include_directories(mp3 PRIVATE lame ${lame_SOURCE_DIR}/libmp3lame PUBLIC ${lame_SOURCE_DIR}/include)
target_compile_definitions(mp3 PRIVATE HAVE_CONFIG_H)
if (NOT MSVC)
    target_compile_options(mp3 PRIVATE -w)
endif()

# ---- ZONOS3-Mini: speaking and decoding, without its server ----
function(embed_json source symbol header)
    file(READ ${source} hex HEX)
    string(LENGTH "${hex}" length)
    math(EXPR ZONOS3_EMBED_LEN "${length} / 2")
    string(REGEX REPLACE "([0-9a-f][0-9a-f])" "0x\\1," ZONOS3_EMBED_BYTES "${hex}")
    set(ZONOS3_EMBED_SOURCE ${header})
    set(ZONOS3_EMBED_SYMBOL ${symbol})
    configure_file(${ENGINE}/src/embed-json.h.in ${CMAKE_CURRENT_BINARY_DIR}/generated/${header} @ONLY)
endfunction()
set(REGISTRIES ${zonos3_SOURCE_DIR}/model/src/zonos3/registries)
embed_json(${REGISTRIES}/languages.json zonos3_languages_json zonos3-languages-json.h)
embed_json(${REGISTRIES}/generation.json zonos3_generation_json zonos3-generation-json.h)
embed_json(${REGISTRIES}/short_text.json zonos3_short_text_json zonos3-short-text-json.h)

find_package(Threads REQUIRED)
set(SPEECH zonos3 zonos3-graph zonos3-sampler zonos3-prompt zonos3-tokenizer zonos3-steer zonos3-generation zonos3-text
    zonos3-laci zonos3-short-text zonos3-span-follow zonos3-accent zac wav)
list(TRANSFORM SPEECH PREPEND ${ENGINE}/src/)
list(TRANSFORM SPEECH APPEND .cpp)
add_executable(explica-voz explica-voz.cpp ${SPEECH})
target_include_directories(explica-voz PRIVATE ${ENGINE}/src ${ENGINE}/vendor ${CMAKE_CURRENT_BINARY_DIR}/generated)
target_link_libraries(explica-voz PRIVATE ggml mp3 Threads::Threads)
# The decoder's filters are long sums of floats: let the compiler do several at a time.
if (NOT MSVC)
    set(FILTERS -O3 -fassociative-math -fno-signed-zeros -fno-trapping-math -fno-math-errno)
    if (CMAKE_SYSTEM_PROCESSOR MATCHES "x86_64|AMD64|amd64")
        list(APPEND FILTERS -mavx2 -mfma)
    endif()
    set_source_files_properties(${ENGINE}/src/zac.cpp PROPERTIES COMPILE_OPTIONS "${FILTERS}")
endif()
if (MINGW)
    target_sources(explica-voz PRIVATE windows-math.cpp)            # MinGW's own are ten times slower
    target_compile_definitions(explica-voz PRIVATE __CRT__NO_INLINE)
    target_compile_definitions(ggml-cpu PRIVATE __CRT__NO_INLINE)
endif()
if (APPLE)
    target_link_libraries(explica-voz PRIVATE "-framework Accelerate")     # part of macOS; the decoder uses it
else()
    target_link_options(explica-voz PRIVATE -static)                       # no DLL or library to install next to it
endif()
target_link_options(explica-voz PRIVATE $<$<CONFIG:Release>:-s>)

enable_testing()
add_executable(windows-math-check windows-math.cpp windows-math-check.cpp)
target_compile_definitions(windows-math-check PRIVATE __CRT__NO_INLINE)
add_test(NAME windows-math COMMAND windows-math-check)

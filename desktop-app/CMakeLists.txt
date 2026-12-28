cmake_minimum_required(VERSION 3.21)
project(KakaoDesktopClient VERSION 0.1.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_AUTOMOC ON)

find_package(Qt6 6.5 REQUIRED COMPONENTS Widgets Network)
qt_standard_project_setup()

add_library(kakao_desktop_core STATIC
    src/mainwindow.cpp
    src/mainwindow.h
    src/apiclient.cpp
    src/apiclient.h
)
target_include_directories(kakao_desktop_core PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/src)
target_link_libraries(kakao_desktop_core PUBLIC Qt6::Widgets Qt6::Network)
if(WIN32)
    target_link_libraries(kakao_desktop_core PRIVATE Crypt32)
endif()
if(WIN32)
    target_link_libraries(kakao_desktop_core PRIVATE crypt32)
endif()
if(MSVC)
    target_compile_options(kakao_desktop_core PUBLIC /utf-8)
endif()

set(KAKAO_DESKTOP_BASENAME "KakaoDesktop" CACHE STRING "Windows desktop executable basename (without extension)")
if(NOT KAKAO_DESKTOP_BASENAME STREQUAL "KakaoDesktop")
    find_package(Python3 REQUIRED COMPONENTS Interpreter)
    execute_process(
        COMMAND "${Python3_EXECUTABLE}" -m app.handler.desktop_build_contract validate-name "${KAKAO_DESKTOP_BASENAME}"
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/.."
        RESULT_VARIABLE _basename_result
    )
    if(NOT _basename_result EQUAL 0)
        message(FATAL_ERROR "Invalid KAKAO_DESKTOP_BASENAME")
    endif()
endif()

qt_add_executable(KakaoDesktop WIN32 src/main.cpp)
set_target_properties(KakaoDesktop PROPERTIES OUTPUT_NAME "${KAKAO_DESKTOP_BASENAME}")
target_link_libraries(KakaoDesktop PRIVATE kakao_desktop_core)

include(CTest)
if(BUILD_TESTING)
    find_package(Qt6 6.5 REQUIRED COMPONENTS Test)
    add_executable(kakao_desktop_tests tests/test_desktop.cpp)
    target_link_libraries(kakao_desktop_tests PRIVATE kakao_desktop_core Qt6::Test)
    add_test(NAME desktop_ui COMMAND kakao_desktop_tests)
    set_tests_properties(desktop_ui PROPERTIES ENVIRONMENT "QT_QPA_PLATFORM=offscreen")
endif()

# cmake -DMAP=<linker map> -P check_windows_std_exceptions.cmake
#
# Fails when a linked image takes a standard exception class, or a function that
# throws one, from the locked Skia or Dawn archives (windows_std_exceptions.cpp
# says why). A map line ends in <library>:<object>, which names the copy kept.

# The symbol field must start with the class member or function: names such as
# $unwind$??_Gbad_optional_access@std@@ are exception tables, which the map lists
# for discarded copies too.
set(_exception "^ *[0-9a-f]+:[0-9a-f]+ +([?][?]([01]|_7|_E|_G)([A-Za-z_]*(_error|bad_[a-z_]+)|failure@ios_base)@std@@|[?]clear@ios_base@std@@|[?](clear|setstate)@[?][$]basic_ios@D|[?]_Throw_[a-z_]+@std@@|[?]_Raise@exception@stdext@@)")
set(_archive "(skia|dawn_combined|skparagraph|skshaper|skunicode_core|skunicode_icu|skresources|svg):[^ ]+$")

function(archive_exceptions out_var)
    set(_found)
    foreach(_line IN LISTS ARGN)
        if(_line MATCHES "${_exception}" AND _line MATCHES "${_archive}")
            list(APPEND _found "${_line}")
        endif()
    endforeach()
    set(${out_var} "${_found}" PARENT_SCOPE)
endfunction()

# Controls: the archive's copy is refused, ours and other archive code are not.
set(_name "??0runtime_error@std@@QEAA@PEBD@Z 0000000180001000 f i")
archive_exceptions(_bad " 0001:00000000 ${_name} dawn_combined:time_zone.cc.obj")
archive_exceptions(_good " 0001:00000000 ${_name} windows_std_exceptions.obj"
    " 0001:00000000 ?draw@SkCanvas@@QEAAXXZ 0000000180001000 f skia:SkCanvas.obj"
    " 0002:fcf21000       $unwind$??_Gbad_optional_access@std@@UEAAPEAXI@Z 0000000180000000     svg:svg.SkSVGNode.obj"
    " 0001:fd000000       ?dtor$0@?0??_Throw_bad_optional_access@std@@YAXXZ@4HA 0000000180000000 f   svg:svg.SkSVGNode.obj")
if(NOT _bad OR _good)
    message(FATAL_ERROR "the check does not tell the archives' copies from ours")
endif()

# Theirs calls through a vtable entry that only their classes have.
archive_exceptions(_raise
    " 0001:00000200 ?_Raise@exception@stdext@@QEBAXXZ 0000000180001200 f i dawn_combined:time_zone.cc.obj")
if(NOT _raise)
    message(FATAL_ERROR "the check accepts the archives' _Raise")
endif()

# Stream errors: the class, and the functions that throw it.
foreach(_symbol IN ITEMS
        "??0failure@ios_base@std@@QEAA@PEBDAEBVerror_code@2@@Z"
        "??1failure@ios_base@std@@UEAA@XZ"
        "??_7failure@ios_base@std@@6B@"
        "??_Gfailure@ios_base@std@@UEAAPEAXI@Z"
        "?clear@ios_base@std@@QEAAXH@Z"
        "?clear@ios_base@std@@QEAAXH_N@Z"
        "?clear@?$basic_ios@DU?$char_traits@D@std@@@std@@QEAAXH_N@Z"
        "?setstate@?$basic_ios@DU?$char_traits@D@std@@@std@@QEAAXH_N@Z"
        "?_Throw_system_error_from_std_win_error@std@@YAXW4__std_win_error@@@Z")
    archive_exceptions(_stream
        " 0001:00000300 ${_symbol} 0000000180001300 f i dawn_combined:time_zone.cc.obj")
    if(NOT _stream)
        message(FATAL_ERROR "the check accepts the archives' ${_symbol}")
    endif()
endforeach()

# All members must come from one side, so one of the archives' members next to
# our constructor is refused too.
archive_exceptions(_mixed " 0001:00000000 ${_name} windows_std_exceptions.obj"
    " 0001:00000100 ??1runtime_error@std@@UEAA@XZ 0000000180001100 f i dawn_combined:time_zone.cc.obj")
list(LENGTH _mixed _count)
if(NOT _count EQUAL 1)
    message(FATAL_ERROR "the check accepts members from both sides")
endif()

file(STRINGS "${MAP}" _lines REGEX "@std(ext)?@@")
set(_ours "${_lines}")
list(FILTER _ours INCLUDE REGEX "[?][?]0runtime_error@std@@QEAA@AEBV[?][$]basic_string")
if(NOT _ours)
    message(FATAL_ERROR "${MAP} does not define std::runtime_error, so it proves nothing")
endif()
archive_exceptions(_found ${_lines})
if(_found)
    list(JOIN _found "\n" _found)
    message(FATAL_ERROR "standard exceptions taken from the Skia or Dawn archives:\n${_found}")
endif()
message(STATUS "std::runtime_error comes from: ${_ours}")

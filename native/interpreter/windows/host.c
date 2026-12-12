#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <wchar.h>
#include "cadrumo_platform.h"
#include "contract.h"
#include "build_metadata.h"
#include "launch_guard.h"
#include "launch_profile.h"
#ifndef CADRUMO_DEVELOPMENT
#define CADRUMO_DEVELOPMENT 0
#endif
#define WIDE_LITERAL_(value) L##value
#define WIDE_LITERAL(value) WIDE_LITERAL_(value)

typedef int (__cdecl *bridge_main)(int, wchar_t **, const wchar_t **, int);

/* What this process runs: the declared launch image whose profile defines its environment,
 * and for a console entrypoint its script and optional fixed module. A standalone host has
 * it compiled in; the Cadrumo binary selects it by role at run time. */
typedef struct {
    const char *image;
    const wchar_t *entrypoint;
    const wchar_t *fixed_module;
    int bundled;
} host_role;

static wchar_t *path(cadrumo_context *ctx, uint32_t key) {
    cadrumo_buffer value = {0};
    if (cadrumo_platform_path(ctx, key, &value)) return NULL;
    int count = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS,
        (char *)value.data, (int)value.len, NULL, 0);
    wchar_t *result = count ? calloc((size_t)count + 1, sizeof(wchar_t)) : NULL;
    if (result) MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS,
        (char *)value.data, (int)value.len, result, count);
    cadrumo_platform_release(&value);
    return result;
}

/* A console entrypoint runs one declared console script through the package
 * interpreter, and the Cadrumo binary's interpreter role runs that interpreter itself.
 * sys.executable remains the package interpreter. Hosted by the Cadrumo binary, Python
 * also receives the -X option ROLE_IMAGE_OPTION naming that binary, so the runtime
 * workers and the supervised KDF child it starts re-enter the binary's interpreter role
 * and stay in its process tree. */
#define ROLE_IMAGE_OPTION L"cadrumo_role_image"

static int run_python(bridge_main run, const host_role *role, int argc, wchar_t **argv, wchar_t **paths) {
    /* A fixed module names its own console script in sys.argv[0], as run_entrypoint does,
     * so the usage it prints is the declared entrypoint rather than "-c". */
    static const wchar_t fixed_format[] =
        L"import sys; sys.argv[0] = '%ls'; import %ls as fixed; raise SystemExit(fixed.main())";
    static const wchar_t script_format[] =
        L"import _cadrumo_bootstrap; _cadrumo_bootstrap.run_entrypoint('%ls')";
    const wchar_t *format = role->fixed_module ? fixed_format : script_format;
    const wchar_t *subject = role->fixed_module ? role->fixed_module : role->entrypoint;
    size_t command_size = subject
        ? wcslen(format) + (role->fixed_module ? wcslen(role->entrypoint) : 0) + wcslen(subject) + 1 : 1;
    size_t size = wcslen(paths[0]) + wcslen(WIDE_LITERAL(CADRUMO_EXECUTABLE)) + 2;
#ifdef CADRUMO_LINKED_HOST
    size_t marker_size = wcslen(ROLE_IMAGE_OPTION) + wcslen(argv[0]) + 2;
#else
    size_t marker_size = 1;
#endif
    wchar_t *command = calloc(command_size, sizeof(wchar_t));
    wchar_t *interpreter = calloc(size, sizeof(wchar_t));
    wchar_t *marker = calloc(marker_size, sizeof(wchar_t));
    wchar_t **forwarded = calloc((size_t)argc + 4, sizeof(wchar_t *));
    int result = CADRUMO_HOST_BOOTSTRAP_FAILED_EXIT;
    if (command && interpreter && marker && forwarded
        && (!subject || (role->fixed_module
            ? swprintf_s(command, command_size, format, role->entrypoint, subject)
            : swprintf_s(command, command_size, format, subject)) >= 0)
#ifdef CADRUMO_LINKED_HOST
        && swprintf_s(marker, marker_size, L"%ls=%ls", ROLE_IMAGE_OPTION, argv[0]) >= 0
#endif
        && swprintf_s(interpreter, size, L"%ls\\%ls", paths[0], WIDE_LITERAL(CADRUMO_EXECUTABLE)) >= 0) {
        free(paths[2]);
        paths[2] = interpreter;
        interpreter = NULL;
        int count = 0;
        forwarded[count++] = paths[2];
#ifdef CADRUMO_LINKED_HOST
        forwarded[count++] = L"-X";
        forwarded[count++] = marker;
#endif
        if (subject) {
            forwarded[count++] = L"-c";
            forwarded[count++] = command;
        }
        for (int i = 1; i < argc; ++i) forwarded[count++] = argv[i];
        result = run(count, forwarded, (const wchar_t **)paths, CADRUMO_DEVELOPMENT);
    } else {
        fprintf(stderr, "CADRUMO: cannot prepare the %s interpreter\n", role->image);
    }
    free(command);
    free(interpreter);
    free(marker);
    free(forwarded);
    return result;
}

static int host_main(const host_role *role, int argc, wchar_t **argv) {
    cadrumo_context *ctx = NULL;
    cadrumo_launch_guard *version_guard = NULL;
    cadrumo_buffer error = {0};
    wchar_t *paths[CADRUMO_PATH_KEYS] = {0};
    wchar_t library[32768];
    int interpreter = !role->entrypoint && !role->bundled;
    int result = CADRUMO_HOST_BOOTSTRAP_FAILED_EXIT;
    /* Set when the installed package cannot start this image; reported last, at exit. */
    const char *installation = NULL;
    if (cadrumo_platform_abi() != CADRUMO_PLATFORM_ABI) {
        fprintf(stderr, "CADRUMO: the bundled platform library does not match this program\n");
        installation = CADRUMO_INSTALLATION_REFUSAL_INSTALLATION_DAMAGED;
        goto done;
    }
    uint32_t created = cadrumo_platform_create(CADRUMO_PLATFORM_ABI, &ctx, &error);
    if (created == 5) installation = CADRUMO_INSTALLATION_REFUSAL_INSTALLATION_DAMAGED;
    if (created) goto failure;
    for (uint32_t i = 0; i < CADRUMO_PATH_KEYS; ++i) {
        paths[i] = path(ctx, i);
        if (!paths[i]) goto failure;
    }
    if (!acquire_launch_guard(ctx, &version_guard)) {
        fprintf(stderr, "CADRUMO: installed package is unavailable for launch\n");
        installation = CADRUMO_INSTALLATION_REFUSAL_PACKAGE_UNAVAILABLE;
        goto done;
    }
    if (interpreter && argc == 2 && (!wcscmp(argv[1], L"--version") || !wcscmp(argv[1], L"-V"))) {
        printf("CADRUMO %s build %s (%s), Python %s [%s]\n", CADRUMO_DISPLAY_VERSION,
            CADRUMO_BUILD_NUMBER, CADRUMO_BUILD_DATE, CADRUMO_PYTHON_VERSION,
            CADRUMO_DEVELOPMENT ? "development" : "production");
        result = 0;
        goto done;
    }
    if (!SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32 | LOAD_LIBRARY_SEARCH_USER_DIRS)) goto failure;
    if (!AddDllDirectory(paths[5])) {
        fprintf(stderr, "CADRUMO: missing bundled native library directory (Windows error %lu)\n", GetLastError());
        installation = CADRUMO_INSTALLATION_REFUSAL_INSTALLATION_DAMAGED;
        goto done;
    }
    if (swprintf_s(library, 32768, L"%ls\\%ls", paths[5], WIDE_LITERAL(CADRUMO_RUNTIME)) < 0) goto failure;
    if (!LoadLibraryExW(library, NULL, LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_SYSTEM32)) {
        fprintf(stderr, "CADRUMO: missing or incompatible bundled CPython DLL (Windows error %lu)\n", GetLastError());
        installation = CADRUMO_INSTALLATION_REFUSAL_INSTALLATION_DAMAGED;
        goto done;
    }
    if (swprintf_s(library, 32768, L"%ls\\%ls", paths[5], WIDE_LITERAL(CADRUMO_BRIDGE)) < 0) goto failure;
    HMODULE bridge = LoadLibraryExW(library, NULL,
        LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_SYSTEM32);
    bridge_main run = bridge ? (bridge_main)(void *)GetProcAddress(bridge, "cadrumo_python_main") : NULL;
    if (!run) {
        fprintf(stderr, "CADRUMO: missing or damaged bundled interpreter bridge (Windows error %lu)\n", GetLastError());
        installation = CADRUMO_INSTALLATION_REFUSAL_INSTALLATION_DAMAGED;
        goto done;
    }
    /* The launch profile defines the environment before Python starts. A declared
     * invocation may select its own profile; context paths, isolated Python and
     * package verification are identical for every profile. */
    int defined = define_launch(ctx, role->image, argc, (cadrumo_native_char **)argv, &error);
    if (defined < 0) goto failure;
    if (defined > 0) {
        result = defined;
        goto done;
    }
    if (role->entrypoint) {
        result = run_python(run, role, argc, argv, paths);
    } else if (role->bundled) {
        /* The image stays sys.executable, so a child it starts with sys.executable re-enters
         * this image and its launch profiles; sys.frozen is never set. */
        result = run(argc, argv, (const wchar_t **)paths, CADRUMO_DEVELOPMENT);
    } else if (argc == 2 && !wcscmp(argv[1], L"--check-package")) {
        wchar_t *check[] = {argv[0], L"-c", L"import _cadrumo_bootstrap; _cadrumo_bootstrap.verify(full=True); print('CADRUMO package verified')"};
        result = run(3, check, (const wchar_t **)paths, CADRUMO_DEVELOPMENT);
    } else {
#ifdef CADRUMO_LINKED_HOST
        result = run_python(run, role, argc, argv, paths);
#else
        result = run(argc, argv, (const wchar_t **)paths, CADRUMO_DEVELOPMENT);
#endif
    }
    goto done;
failure:
    if (error.data) fprintf(stderr, "CADRUMO: %.*s\n", (int)error.len, error.data);
    else fprintf(stderr, "CADRUMO: native bootstrap failed (Windows error %lu)\n", GetLastError());
done:
    if (installation) result = refuse_installation(installation, role->image);
    /* Keep the single version guard alive through DLL detach and process exit.
     * The OS closes its lease handle after all package exit code has finished. */
    cadrumo_platform_release(&error);
    cadrumo_platform_destroy(ctx);
    for (int i = 0; i < CADRUMO_PATH_KEYS; ++i) free(paths[i]);
    return result;
}

#ifdef CADRUMO_LINKED_HOST
/* The Cadrumo binary's entry into a role hosted by the interpreter: a console entrypoint,
 * or the interpreter itself when entrypoint is NULL. argv[0] is the binary and the
 * remaining arguments are the script's or the interpreter's; the role argument has already
 * been removed. */
int cadrumo_host_entrypoint(const char *image, const wchar_t *entrypoint, int argc, wchar_t **argv) {
    if (!image || argc < 1 || !argv || !argv[0]) return 2;
    host_role role = {image, entrypoint, NULL, 0};
    return host_main(&role, argc, argv);
}
#else
int wmain(int argc, wchar_t **argv) {
#if defined(CADRUMO_ENTRYPOINT) && defined(CADRUMO_FIXED_MODULE)
    static const host_role role = {CADRUMO_LAUNCH_IMAGE, WIDE_LITERAL(CADRUMO_ENTRYPOINT),
        WIDE_LITERAL(CADRUMO_FIXED_MODULE), 0};
#elif defined(CADRUMO_ENTRYPOINT)
    static const host_role role = {CADRUMO_LAUNCH_IMAGE, WIDE_LITERAL(CADRUMO_ENTRYPOINT), NULL, 0};
#elif defined(CADRUMO_BUNDLED_IMAGE)
    static const host_role role = {CADRUMO_LAUNCH_IMAGE, NULL, NULL, 1};
#else
    static const host_role role = {CADRUMO_LAUNCH_IMAGE, NULL, NULL, 0};
#endif
    return host_main(&role, argc, argv);
}
#endif

#ifndef CADRUMO_INTERPRETER_LAUNCH_PROFILE_H
#define CADRUMO_INTERPRETER_LAUNCH_PROFILE_H
#include <stdint.h>
#include <stdio.h>
#include "cadrumo_platform.h"
#include "contract.h"

/* An image's identity is compiled in: an entrypoint is its console script, a
 * bundled image is the distribution image it is declared as, and the interpreter
 * is the generic Python image. No environment value selects it. */
#if defined(CADRUMO_ENTRYPOINT) && defined(CADRUMO_BUNDLED_IMAGE)
#error "An interpreter host is either a console entrypoint or a bundled image"
#elif defined(CADRUMO_ENTRYPOINT)
#define CADRUMO_LAUNCH_IMAGE CADRUMO_ENTRYPOINT
#elif defined(CADRUMO_BUNDLED_IMAGE)
#define CADRUMO_LAUNCH_IMAGE CADRUMO_BUNDLED_IMAGE
#else
#define CADRUMO_LAUNCH_IMAGE CADRUMO_LAUNCH_IMAGE_PYTHON
#endif

/* The refusal line is the last standard-error line before the host exits; it
 * names a closed code and a declared subject, never a value. */
static void write_launch_refusal(const cadrumo_buffer *line) {
    fflush(stdout);
    fprintf(stderr, "%.*s\n", (int)line->len, (const char *)line->data);
    fflush(stderr);
}

/* A host failure that is neither refusal: memory, a storage root the platform refuses,
 * or an argument the interpreter cannot be prepared with. CPython's own flush failure
 * is 120, so the host never exits with it. */
#define CADRUMO_HOST_BOOTSTRAP_FAILED_EXIT 123

/* The installed package cannot start this image: a file it needs is missing or unusable,
 * the package is being replaced, or its bundled CPython does not match. Only a reinstall
 * repairs it, so the line, written last like a launch refusal, names a declared code and
 * the image and nothing else; the returned status is reserved for it. */
static int refuse_installation(const char *code, const char *image) {
    fflush(stdout);
    fprintf(stderr, "{\"native_refusal\":\"%s\",\"subject\":\"%s\"}\n", code, image);
    fflush(stderr);
    return CADRUMO_INSTALLATION_UNAVAILABLE_EXIT;
}

/* Define this process's environment from the profile the image's invocation selects.
 * Returns 0 when defined, CADRUMO_LAUNCH_PROFILE_REFUSED_EXIT after reporting a
 * refusal, or -1 with the platform's message in error. Python has not started. */
static int define_launch(cadrumo_context *ctx, const char *image, int argc, cadrumo_native_char **argv,
    cadrumo_buffer *error) {
    uint32_t count = argc > 1 ? (uint32_t)(argc - 1) : 0;
    uint32_t status = cadrumo_platform_define(ctx, image, count,
        (const cadrumo_native_char *const *)(argv + 1), error);
    if (status == 0) return 0;
    if (status == 4) {
        write_launch_refusal(error);
        cadrumo_platform_release(error);
        return CADRUMO_LAUNCH_PROFILE_REFUSED_EXIT;
    }
    return -1;
}
#endif

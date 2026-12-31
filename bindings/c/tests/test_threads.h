/* The few thread calls the tests of the C interface need, on every platform. */
#ifndef VELLUM_HOST_C_TEST_THREADS_H
#define VELLUM_HOST_C_TEST_THREADS_H

#if defined(_WIN32)
#include <windows.h>

typedef struct test_thread {
    HANDLE handle;
    void* (*body)(void*);
    void* context;
} test_thread;

static DWORD WINAPI test_thread_main(LPVOID thread) {
    ((test_thread*)thread)->body(((test_thread*)thread)->context);
    return 0;
}

/* The thread reads `thread`, so it must stay in place until it is joined. */
static int test_thread_start(test_thread* thread, void* (*body)(void*), void* context) {
    thread->body = body;
    thread->context = context;
    thread->handle = CreateThread(NULL, 0, test_thread_main, thread, 0, NULL);
    return thread->handle != NULL;
}

static void test_thread_join(test_thread* thread) {
    WaitForSingleObject(thread->handle, INFINITE);
    CloseHandle(thread->handle);
}

static void test_thread_yield(void) { SwitchToThread(); }
#else
#include <pthread.h>
#include <sched.h>

typedef pthread_t test_thread;

static int test_thread_start(test_thread* thread, void* (*body)(void*), void* context) {
    return pthread_create(thread, NULL, body, context) == 0;
}

static void test_thread_join(test_thread* thread) { pthread_join(*thread, NULL); }

static void test_thread_yield(void) { sched_yield(); }
#endif

#endif

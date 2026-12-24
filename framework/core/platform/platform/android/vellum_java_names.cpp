// The Java names an app declares for the platform library. Each runs the function
// behind the older com.pulp name, which stays for Pulp's own app.

#include <jni.h>

extern "C" {

JNIEXPORT void JNICALL Java_com_pulp_PulpFileProvider_nativeInitAssets(JNIEnv*, jobject, jobject);
JNIEXPORT void JNICALL Java_com_pulp_PulpFileProvider_nativeSetAppDataDir(JNIEnv*, jobject, jstring);
JNIEXPORT void JNICALL Java_com_pulp_PulpActivity_nativeOnPermissionResult(JNIEnv*, jobject, jint,
                                                                           jboolean);

JNIEXPORT void JNICALL
Java_com_vellum_VellumFileProvider_nativeInitAssets(JNIEnv* env, jclass type, jobject context) {
    Java_com_pulp_PulpFileProvider_nativeInitAssets(env, type, context);
}

JNIEXPORT void JNICALL
Java_com_vellum_VellumFileProvider_nativeSetAppDataDir(JNIEnv* env, jclass type, jstring directory) {
    Java_com_pulp_PulpFileProvider_nativeSetAppDataDir(env, type, directory);
}

JNIEXPORT void JNICALL
Java_com_vellum_VellumPermissions_nativeOnPermissionResult(JNIEnv* env, jclass type, jint permission,
                                                           jboolean granted) {
    Java_com_pulp_PulpActivity_nativeOnPermissionResult(env, type, permission, granted);
}

}  // extern "C"

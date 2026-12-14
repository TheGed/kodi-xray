// SPDX-License-Identifier: GPL-2.0-or-later
// A single read-only stream for a paused Kodi video. No media path or network access.
#include "api/addon-instance/vfs.h"
#include "system.h"
#include "versions.h"
#include "jni.h"
#include "dex.inc"

static AddonToKodiFuncTable_Addon* host;
static unsigned char busy;
static jint frame[1920*1080];
static size_t cursor;
static void wipe() {
    auto v=static_cast<volatile jint*>(frame);
    for(size_t i=0;i<1920*1080;i++)v[i]=0;
    cursor=0;
}
static const char marker[] = "special://temp/kodi-xray-snapshot.request";

static bool authorize(const VFSURL* url) {
    if (!url || !url->url) return false;
    const char* s = url->url;
    const char* prefix = "xraysnapshot://local/";
    while (*prefix) if (*s++ != *prefix++) return false;
    for (int i = 0; i < 32; i++)
        if (!((s[i] >= '0' && s[i] <= '9') || (s[i] >= 'a' && s[i] <= 'f'))) return false;
    if (s[32]) return false;
    auto fs = host->kodi_filesystem;
    if (!fs) return false;
    auto base = host->kodiBase;
    void* file = fs->open_file(base,marker,0);
    if (!file) return false;
    char data[33];
    auto count = fs->read_file(base,file,data,sizeof(data));
    fs->close_file(base,file);
    if (count != 32) return false;
    unsigned diff = 0;
    for (int i=0;i<32;i++) diff |= data[i]^s[i];
    return !diff && fs->delete_file(base,marker);
}

// The only executable bytes are the class compiled and linked into this build.
// Copy them into Java-owned memory so callbacks cannot outlive a native DEX buffer.
static int invoke(JNIEnv* env, const char* name) {
    jclass buffers = env->FindClass("java/nio/ByteBuffer");
    if (!buffers) return -40;
    jmethodID wrap = env->GetStaticMethodID(buffers,"wrap","([B)Ljava/nio/ByteBuffer;");
    if (!wrap) return -41;
    jbyteArray bytes = env->NewByteArray(sizeof(dex));
    if (!bytes) return -42;
    env->SetByteArrayRegion(bytes,0,sizeof(dex),reinterpret_cast<const jbyte*>(dex));
    if (env->ExceptionCheck()) return -43;
    jobject buffer = env->CallStaticObjectMethod(buffers,wrap,bytes);
    if (!buffer || env->ExceptionCheck()) return -44;
    jclass loaders = env->FindClass("java/lang/ClassLoader");
    if (!loaders) return -45;
    auto getSystem = env->GetStaticMethodID(loaders,"getSystemClassLoader","()Ljava/lang/ClassLoader;");
    if (!getSystem) return -46;
    jobject parent = env->CallStaticObjectMethod(loaders,getSystem);
    if (!parent || env->ExceptionCheck()) return -47;
    jclass type = env->FindClass("dalvik/system/InMemoryDexClassLoader");
    if (!type) return -48;
    auto ctor = env->GetMethodID(type,"<init>","(Ljava/nio/ByteBuffer;Ljava/lang/ClassLoader;)V");
    if (!ctor) return -49;
    jobject loader=env->NewObject(type,ctor,buffer,parent);
    if (!loader || env->ExceptionCheck()) return -50;
    auto load = env->GetMethodID(loaders,"loadClass","(Ljava/lang/String;)Ljava/lang/Class;");
    if (!load) return -51;
    auto target=env->NewStringUTF("kodi.xray.Snapshot");
    if (!target) return -52;
    jclass entry = static_cast<jclass>(env->CallObjectMethod(loader,load,target));
    if (!entry || env->ExceptionCheck()) return -53;
    auto check = env->GetStaticMethodID(entry,"check","(Ljava/lang/String;Ljava/nio/ByteBuffer;)I");
    if (!check) return -54;
    auto pkg=env->NewStringUTF(name);
    if (!pkg) return -55;
    jobject out = env->NewDirectByteBuffer(frame, sizeof(frame));
    if (!out) return -57;
    jint result = env->CallStaticIntMethod(entry, check, pkg, out);
    if (env->ExceptionCheck()) return -56;
    if (result != 0) return result;

    // Android ARGB_8888 memory is RGBA. The engine expects Kodi's BGRA.
    auto pixels = reinterpret_cast<uint32_t*>(frame);
    uint32_t alpha = 0xffffffffu;
    uint32_t colors = 0;
    for (int i = 0; i < 1920 * 1080; ++i) {
        uint32_t x = pixels[i];
        alpha &= x;
        colors |= x;
        pixels[i] = (x & 0xff00ff00u) | ((x & 0x00ff0000u) >> 16) | ((x & 255u) << 16);
    }
    return (alpha >> 24) == 255 && (colors & 0xffffffu) ? 0 : -19;
}

static int run() {
    auto system = static_cast<AddonToKodiFuncTable_android_system*>(
        host->kodi_addon->get_interface(host->kodiBase,INTERFACE_ANDROID_SYSTEM_NAME,INTERFACE_ANDROID_SYSTEM_VERSION));
    if (!system || !system->get_sdk_version || system->get_sdk_version() < 26) return -30;
    if (!system->get_class_name || !system->get_jni_env) return -31;
    const char* name = system->get_class_name();
    auto env=static_cast<JNIEnv*>(system->get_jni_env());
    if (!name || !env || env->ExceptionCheck()) return -32;
    if (env->PushLocalFrame(24)<0) { env->ExceptionClear(); return -33; }
    int code=invoke(env,name);
    if (env->ExceptionCheck()) env->ExceptionClear();
    env->PopLocalFrame(nullptr);
    return code;
}

static void* begin(const AddonInstance_VFSEntry*, const VFSURL* url) {
    if (__atomic_test_and_set(&busy,__ATOMIC_ACQUIRE)) return nullptr;
    if (authorize(url)) {
        if (run() == 0) {
            cursor = 0;
            return frame;
        }
        wipe();
    }
    __atomic_clear(&busy,__ATOMIC_RELEASE);
    return nullptr;
}
static int64_t length(const AddonInstance_VFSEntry*,void* p) {return p==frame?(int64_t)sizeof(frame):-1;}
static int64_t position(const AddonInstance_VFSEntry*,void* p) {return p==frame?(int64_t)cursor:-1;}
static ssize_t consume(const AddonInstance_VFSEntry*,void* p,uint8_t* out,size_t n) {
    if (p!=frame || !out || cursor>sizeof(frame)) return -1;
    size_t len=n<sizeof(frame)-cursor?n:sizeof(frame)-cursor;
    auto bytes=reinterpret_cast<const uint8_t*>(frame);
    for(size_t i=0;i<len;i++) out[i]=bytes[cursor+i];
    cursor+=len;
    return len;
}
static bool release(const AddonInstance_VFSEntry*,void* p) {
    if (p!=frame) return false;
    wipe();
    __atomic_clear(&busy,__ATOMIC_RELEASE);
    return true;
}

static ADDON_STATUS create(KODI_ADDON_HDL, KODI_ADDON_INSTANCE_STRUCT* inst) {
    if (!inst || !inst->info || inst->info->type!=ADDON_INSTANCE_VFS || !inst->vfs || !inst->vfs->toAddon)
        return ADDON_STATUS_NOT_IMPLEMENTED;
    inst->hdl=inst->vfs;
    inst->vfs->toAddon->addonInstance=inst->hdl;
    auto fn=inst->vfs->toAddon;
    fn->open=begin; fn->read=consume; fn->close=release;
    fn->get_length=length; fn->get_position=position;
    return ADDON_STATUS_OK;
}
static void destroy(KODI_ADDON_HDL, KODI_ADDON_INSTANCE_STRUCT* inst) { inst->hdl=nullptr; }
#define EXPORT extern "C" __attribute__((visibility("default")))
EXPORT const char* ADDON_GetTypeVersion(int t) { return kodi::addon::GetTypeVersion(t); }
EXPORT const char* ADDON_GetTypeMinVersion(int t) { return kodi::addon::GetTypeMinVersion(t); }
EXPORT ADDON_STATUS ADDON_Create(KODI_HANDLE hdl) {
    auto api=static_cast<AddonGlobalInterface*>(hdl);
    if (!api || !api->toAddon || !api->toKodi || !api->toKodi->kodi_addon) return ADDON_STATUS_PERMANENT_FAILURE;
    host=api->toKodi;
    api->addonBase=host;
    api->toAddon->create_instance=create;
    api->toAddon->destroy_instance=destroy;
    return ADDON_STATUS_OK;
}

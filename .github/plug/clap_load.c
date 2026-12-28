#include <clap/clap.h>
#include <dlfcn.h>
#include <stdio.h>
static const void *ext(const clap_host_t *h, const char *id) { (void)h; (void)id; return 0; }
static void nop(const clap_host_t *h) { (void)h; }
int main(int argc, char **argv) {
    void *lib = argc > 1 ? dlopen(argv[1], RTLD_NOW | RTLD_LOCAL) : 0;
    if (!lib) { printf("NOT LOADED: %s\n", dlerror()); return 1; }
    const clap_plugin_entry_t *e = dlsym(lib, "clap_entry");
    if (!e || !e->init(argv[1])) { puts("no entry"); return 2; }
    const clap_plugin_factory_t *f = e->get_factory(CLAP_PLUGIN_FACTORY_ID);
    const clap_plugin_descriptor_t *d = f->get_plugin_descriptor(f, 0);
    clap_host_t host = {CLAP_VERSION_INIT, 0, "trial", "trial", "", "1", ext, nop, nop, nop};
    const clap_plugin_t *p = f->create_plugin(f, &host, d->id);
    if (!p || !p->init(p)) { puts("no instance"); return 3; }
    const clap_plugin_gui_t *g = p->get_extension(p, CLAP_EXT_GUI);
    printf("LOADED %s, x11 editor offered: %d\n", d->name, g && g->is_api_supported(p, CLAP_WINDOW_API_X11, false));
    p->destroy(p); e->deinit();
    return 0;
}

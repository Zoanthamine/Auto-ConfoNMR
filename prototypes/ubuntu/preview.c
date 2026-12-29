/* GTK 3 first-screen probe. Only a desktop shell, no Python or embedded browser.
 * The fallback declarations allow the same source to build on minimal Ubuntu
 * systems with only the native GTK runtime and GNU compiler backend available. */
#ifdef MINIMAL_BUILD
typedef void GtkWidget;
typedef void GdkPixbuf;
extern void gtk_init(int *, char ***), gtk_main(void), gtk_main_quit(void);
extern void *gtk_window_new(int), *gtk_label_new(const char *), *gtk_box_new(int, int);
extern void gtk_window_set_title(void *, const char *), gtk_window_set_default_size(void *, int, int);
extern void gtk_container_set_border_width(void *, unsigned), gtk_container_add(void *, void *);
extern void gtk_box_pack_start(void *, void *, int, int, unsigned), gtk_label_set_markup(void *, const char *);
extern void gtk_label_set_xalign(void *, float), gtk_widget_show_all(void *);
extern void *gtk_button_new_with_label(const char *), *gtk_widget_get_window(void *);
extern int gtk_widget_get_mapped(void *), gtk_widget_get_allocated_width(void *), gtk_widget_get_allocated_height(void *);
extern unsigned long g_signal_connect_data(void *,const char *,void (*)(void),void *, void *, int);
extern unsigned g_timeout_add(unsigned, int (*)(void *), void *);
extern GdkPixbuf *gdk_pixbuf_get_from_window(void *,int,int,int,int);
extern int gdk_pixbuf_save(GdkPixbuf *,const char *,const char *,void **,...);
extern int strcmp(const char *, const char *);
#define GTK_WINDOW(x) (x)
#define GTK_BOX(x) (x)
#define GTK_LABEL(x) (x)
#define GTK_CONTAINER(x) (x)
#define GTK_WINDOW_TOPLEVEL 0
#define GTK_ORIENTATION_VERTICAL 1
#define G_CALLBACK(f) ((void (*)(void))(f))
#else
#include <gtk/gtk.h>
#include <string.h>
#endif

static int status;

static int proof(void *ptr) {
    GtkWidget *window = ptr;
    int width = gtk_widget_get_allocated_width(window);
    int height = gtk_widget_get_allocated_height(window);
    GdkPixbuf *image = gdk_pixbuf_get_from_window(gtk_widget_get_window(window), 0, 0, width, height);
    status = !(gtk_widget_get_mapped(window) && width >= 560 && height >= 300 &&
               image && gdk_pixbuf_save(image, "ubuntu.png", "png", 0, (char *)0));
    gtk_main_quit();
    return 0;
}

static void line(GtkWidget *box, const char *text) {
    GtkWidget *label = gtk_label_new(0);
    gtk_label_set_markup(GTK_LABEL(label), text);
    gtk_label_set_xalign(GTK_LABEL(label), 0.0f);
    gtk_box_pack_start(GTK_BOX(box), label, 0, 0, 0);
}

int main(int argc, char **argv) {
    int capture = argc == 2 && !strcmp(argv[1], "--probe");
    if (argc != 1 && !capture) return 2;
    gtk_init(&argc, &argv);
    GtkWidget *window = gtk_window_new(GTK_WINDOW_TOPLEVEL);
    gtk_window_set_title(GTK_WINDOW(window), "Auto-ConfoNMR | Desktop preview");
    gtk_window_set_default_size(GTK_WINDOW(window), 640, 336);
    gtk_container_set_border_width(GTK_CONTAINER(window), 34);
    GtkWidget *box = gtk_box_new(GTK_ORIENTATION_VERTICAL, 19);
    gtk_container_add(GTK_CONTAINER(window), box);
    line(box, "<span foreground='#05645a' weight='bold'>Auto-ConfoNMR    /    Ubuntu    x86-64</span>");
    line(box, "<span size='xx-large' weight='bold' foreground='#152f36'>Desktop setup preview</span>");
    line(box, "This offline preview opens without Python or a web browser.");
    line(box, "Modeling will be the default. Compute tools stay optional.");
    line(box, "<span foreground='#844715'>Prototype only. No installations or jobs will be started.</span>");
    GtkWidget *done = gtk_button_new_with_label("Close preview");
    gtk_box_pack_start(GTK_BOX(box), done, 0, 0, 0);
    g_signal_connect_data(window, "destroy", G_CALLBACK(gtk_main_quit), 0, 0, 0);
    g_signal_connect_data(done, "clicked", G_CALLBACK(gtk_main_quit), 0, 0, 0);
    gtk_widget_show_all(window);
    if (capture) {
        status = 1;
        g_timeout_add(600, proof, window);
    }
    gtk_main();
    return status;
}

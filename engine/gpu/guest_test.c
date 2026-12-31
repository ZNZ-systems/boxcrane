// For ../gpu_test.py: a program in a VM that uses the GPU, or tries to do harm with it. It loads the
// driver of Boxcrane itself, so it needs no Vulkan loader, and runs in any image.
//
//   info                    what the GPU is
//   rounds N [VALUES]       N times: write numbers, have a shader compute with them, check all results
//   work [NAME]             the same without an end, with one line for every hundred rounds
//   endless [quiet]         a shader without an end. quiet: and the program does not wait for it
//   backlog SECONDS         so much work at once, in parts of about two seconds, and nobody waits for it
//   hog MIB [map|fill]      allocates pieces of so many MiB until that fails. map: and writes to all of
//                           it. fill: and the GPU does. Then it waits a while
//   hoard MIB               the same, but gives each piece back while another process still has it mapped.
//                           Then it asks for one that only the GPU uses
//   clutter                 makes objects without an end that need no memory of the GPU
//   jump                    runs code from memory of the GPU
//   crowd N                 opens the GPU N times at once
//   nonsense N              sends N times what no driver would, each time as a new program
//   flood                   thousands of commands that nobody waits for
//   kernel                  gives memory to a system call that the GPU has lost
//
// Exit codes: 0 fine, 1 wrong results, 2 the GPU was lost, 3 something else failed.
#define VK_NO_PROTOTYPES
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include <vulkan/vulkan_core.h>
#include "guest_test.h"

#ifdef __GLIBC__
#define DRIVER "/dev/boxcrane-gpu/glibc.so"
#else
#define DRIVER "/dev/boxcrane-gpu/musl.so"
#endif

static PFN_vkGetInstanceProcAddr find;
static VkInstance instance;
static VkPhysicalDevice physical;
static VkDevice device;
static VkQueue queue;
static uint32_t shared_type, private_type;

#define VK(name) ((PFN_##name)find(instance, #name))

static void must(VkResult r, const char *what) {
    if (r == VK_SUCCESS) return;
    printf("%s: %d\n", what, r);
    exit(r == VK_ERROR_DEVICE_LOST ? 2 : 3);
}
#define MUST(name, ...) must(VK(name)(__VA_ARGS__), #name)

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (double)t.tv_sec + (double)t.tv_nsec / 1e9;
}

static void open_gpu(void) {
    if (!find) {
        void *lib = dlopen(DRIVER, RTLD_NOW | RTLD_LOCAL);
        if (!lib) { printf("%s\n", dlerror()); exit(3); }
        find = (PFN_vkGetInstanceProcAddr)dlsym(lib, "vk_icdGetInstanceProcAddr");
    }
    const VkApplicationInfo app = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .apiVersion = VK_API_VERSION_1_3};
    const VkInstanceCreateInfo info = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app};
    instance = NULL;
    must(((PFN_vkCreateInstance)find(NULL, "vkCreateInstance"))(&info, NULL, &instance), "vkCreateInstance");
    uint32_t n = 1;
    const VkResult r = VK(vkEnumeratePhysicalDevices)(instance, &n, &physical);
    if ((r != VK_SUCCESS && r != VK_INCOMPLETE) || n == 0) { printf("no GPU: %d\n", r); exit(3); }
    const float priority = 1;
    const VkDeviceQueueCreateInfo q = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueCount = 1, .pQueuePriorities = &priority};
    const VkDeviceCreateInfo d = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .queueCreateInfoCount = 1, .pQueueCreateInfos = &q};
    MUST(vkCreateDevice, physical, &d, NULL, &device);
    VK(vkGetDeviceQueue)(device, 0, 0, &queue);
    VkPhysicalDeviceMemoryProperties m;
    VK(vkGetPhysicalDeviceMemoryProperties)(physical, &m);
    shared_type = private_type = 0;
    for (uint32_t i = 0; i < m.memoryTypeCount; i++) {
        const VkMemoryPropertyFlags f = m.memoryTypes[i].propertyFlags;
        if ((f & 6) == 6) shared_type = i; // the program and the GPU see each other's changes
        if ((f & 1) && !(f & 2)) private_type = i; // only for the GPU
    }
}

struct buffer { VkBuffer buffer; VkDeviceMemory memory; uint32_t *at; };

static VkResult make_buffer(struct buffer *b, uint64_t size, uint32_t type, int map) {
    const VkBufferCreateInfo info = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = size, .usage = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT};
    VkResult r = VK(vkCreateBuffer)(device, &info, NULL, &b->buffer);
    if (r) return r;
    VkMemoryRequirements need;
    VK(vkGetBufferMemoryRequirements)(device, b->buffer, &need);
    if (!(need.memoryTypeBits >> type & 1)) type = shared_type;
    const VkMemoryAllocateInfo a = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = need.size, .memoryTypeIndex = type};
    if ((r = VK(vkAllocateMemory)(device, &a, NULL, &b->memory))) return r;
    if ((r = VK(vkBindBufferMemory)(device, b->buffer, b->memory, 0))) return r;
    return map ? VK(vkMapMemory)(device, b->memory, 0, size, 0, (void **)&b->at) : VK_SUCCESS;
}

#define MUST_MAKE(...) must(make_buffer(__VA_ARGS__), "memory")

static struct buffer in, out;
static VkPipeline pipeline;
static VkPipelineLayout layout;
static VkDescriptorSet set;
static VkCommandBuffer commands;
static VkFence fence;

static void make_job(const uint32_t *code, size_t size, uint32_t values) {
    must(make_buffer(&in, 4ull * values, shared_type, 1), "memory");
    must(make_buffer(&out, 4ull * values, shared_type, 1), "memory");
    const VkShaderModuleCreateInfo s = {.sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, .codeSize = size, .pCode = code};
    VkShaderModule shader;
    MUST(vkCreateShaderModule, device, &s, NULL, &shader);
    const VkDescriptorSetLayoutBinding b[2] = {
        {.binding = 0, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = 1, .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT},
        {.binding = 1, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = 1, .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT},
    };
    const VkDescriptorSetLayoutCreateInfo dl = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, .bindingCount = 2, .pBindings = b};
    VkDescriptorSetLayout sets;
    MUST(vkCreateDescriptorSetLayout, device, &dl, NULL, &sets);
    const VkPushConstantRange push = {VK_SHADER_STAGE_COMPUTE_BIT, 0, 4};
    const VkPipelineLayoutCreateInfo pl = {.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1, .pSetLayouts = &sets, .pushConstantRangeCount = 1, .pPushConstantRanges = &push};
    MUST(vkCreatePipelineLayout, device, &pl, NULL, &layout);
    const VkComputePipelineCreateInfo p = {.sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO, .layout = layout,
        .stage = {.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_COMPUTE_BIT, .module = shader, .pName = "main"}};
    MUST(vkCreateComputePipelines, device, VK_NULL_HANDLE, 1, &p, NULL, &pipeline);
    const VkDescriptorPoolSize ps = {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 2};
    const VkDescriptorPoolCreateInfo dp = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, .maxSets = 1, .poolSizeCount = 1, .pPoolSizes = &ps};
    VkDescriptorPool pool;
    MUST(vkCreateDescriptorPool, device, &dp, NULL, &pool);
    const VkDescriptorSetAllocateInfo da = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, .descriptorPool = pool, .descriptorSetCount = 1, .pSetLayouts = &sets};
    MUST(vkAllocateDescriptorSets, device, &da, &set);
    const VkDescriptorBufferInfo bi[2] = {{in.buffer, 0, VK_WHOLE_SIZE}, {out.buffer, 0, VK_WHOLE_SIZE}};
    VkWriteDescriptorSet w[2] = {{0}};
    for (uint32_t i = 0; i < 2; i++) w[i] = (VkWriteDescriptorSet){.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = set, .dstBinding = i, .descriptorCount = 1, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .pBufferInfo = &bi[i]};
    VK(vkUpdateDescriptorSets)(device, 2, w, 0, NULL);
}

static void make_commands(void) {
    const VkCommandPoolCreateInfo cp = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT};
    VkCommandPool pool;
    MUST(vkCreateCommandPool, device, &cp, NULL, &pool);
    const VkCommandBufferAllocateInfo ca = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = pool, .commandBufferCount = 1};
    MUST(vkAllocateCommandBuffers, device, &ca, &commands);
    const VkFenceCreateInfo f = {.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
    MUST(vkCreateFence, device, &f, NULL, &fence);
}

static void begin(void) {
    const VkCommandBufferBeginInfo b = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO, .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT};
    MUST(vkBeginCommandBuffer, commands, &b);
}

static void enqueue(VkCommandBuffer what, VkFence done) {
    const VkSubmitInfo s = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &what};
    MUST(vkQueueSubmit, queue, 1, &s, done);
}

static void submit(VkFence done) {
    MUST(vkEndCommandBuffer, commands);
    enqueue(commands, done);
}

// Commands that fill a buffer so many times, one after the other.
static void fill(VkBuffer buffer, int times, VkCommandBufferUsageFlags flags) {
    const VkCommandBufferBeginInfo b = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO, .flags = flags};
    MUST(vkBeginCommandBuffer, commands, &b);
    const VkMemoryBarrier wait = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER, .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT, .dstAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT};
    for (int i = 0; i < times; i++) {
        VK(vkCmdFillBuffer)(commands, buffer, 0, VK_WHOLE_SIZE, (uint32_t)i + 1);
        VK(vkCmdPipelineBarrier)(commands, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT, 0, 1, &wait, 0, NULL, 0, NULL);
    }
}

static void finish(void) {
    submit(fence);
    MUST(vkWaitForFences, device, 1, &fence, VK_TRUE, UINT64_MAX);
    MUST(vkResetFences, device, 1, &fence);
}

static void record(uint32_t key, uint32_t groups) {
    begin();
    VK(vkCmdBindPipeline)(commands, VK_PIPELINE_BIND_POINT_COMPUTE, pipeline);
    VK(vkCmdBindDescriptorSets)(commands, VK_PIPELINE_BIND_POINT_COMPUTE, layout, 0, 1, &set, 0, NULL);
    VK(vkCmdPushConstants)(commands, layout, VK_SHADER_STAGE_COMPUTE_BIT, 0, 4, &key);
    VK(vkCmdDispatch)(commands, groups, 1, 1);
}

static void dispatch(uint32_t key, uint32_t groups) {
    record(key, groups);
    finish();
}

static uint64_t one_round(uint32_t key, uint32_t values) {
    for (uint32_t i = 0; i < values; i++) in.at[i] = i * 2654435761u + key;
    dispatch(key, (values + 63) / 64);
    uint64_t wrong = 0;
    for (uint32_t i = 0; i < values; i++) wrong += out.at[i] != (((i * 2654435761u + key) * 1664525u + key) ^ i);
    return wrong;
}

// The numbers of <drm/virtgpu_drm.h>, which images do not have.
static int raw_open(void) {
    const int fd = open("/dev/dri/renderD128", O_RDWR | O_CLOEXEC);
    struct { uint64_t param, value; } setting[2] = {{1, 4}, {2, 64}}; // VIRTGPU_CONTEXT_PARAM_CAPSET_ID: Venus, and _NUM_RINGS
    struct { uint32_t count, pad; uint64_t at; } init = {2, 0, (uint64_t)(uintptr_t)setting};
    if (fd < 0 || ioctl(fd, _IOWR('d', 0x4b, init), &init)) { perror("open"); exit(3); }
    return fd;
}

// Memory by its number, or new memory for 0. NULL if Linux does not map it.
static uint32_t *raw_memory(int fd, uint64_t id, uint64_t size, int access) {
    struct { uint32_t mem, flags, bo, res; uint64_t size; uint32_t pad, cmd_size; uint64_t cmd, id; } blob = {.mem = 2, .flags = 1, .size = size, .id = id};
    if (ioctl(fd, _IOWR('d', 0x4a, blob), &blob)) return NULL;
    struct { uint64_t offset; uint32_t handle, pad; } map = {0, blob.bo, 0};
    if (ioctl(fd, _IOWR('d', 0x41, map), &map)) return NULL;
    uint32_t *at = mmap(NULL, size, access, MAP_SHARED, fd, (off_t)map.offset);
    return at == MAP_FAILED ? NULL : at;
}

// Answers a descriptor that can be read once the command is done, or -1.
static int raw_send(int fd, const void *bytes, uint32_t size, uint32_t ring) {
    struct { uint32_t flags, size; uint64_t command, handles; uint32_t count; int32_t fence; uint32_t ring, stride, ins, outs; uint64_t in, out; } run =
        {.flags = 2 | 4, .size = size, .command = (uint64_t)(uintptr_t)bytes, .fence = -1, .ring = ring}; // a fence, on that ring
    return ioctl(fd, _IOWR('d', 0x42, run), &run) ? -1 : run.fence;
}

static void await(int fence) {
    struct pollfd p = {fence, POLLIN, 0};
    if (fence < 0 || poll(&p, 1, 10000) != 1) { printf("a command without an end\n"); exit(3); }
    close(fence);
}

static int nonsense(int times) {
    srandom(1);
    static uint8_t bytes[65536];
    for (int i = 0; i < times; i++) {
        const int fd = raw_open();
        const uint32_t size = 4 * (1 + (uint32_t)random() % (i % 2 ? 16 : 16384));
        for (uint32_t k = 0; k < size; k++) bytes[k] = (uint8_t)random();
        // Half of them begin like a command that there is.
        if (i % 4 < 2) { memset(bytes, 0, 8); bytes[0] = (uint8_t)(random() % 250); }
        raw_memory(fd, i % 3 ? (uint64_t)random() : 0, 16384ull << random() % 24, PROT_READ);
        await(raw_send(fd, bytes, size, (uint32_t)i % 64));
        close(fd);
    }
    return 0;
}

static int flood(void) {
    const int fd = raw_open();
    int last = -1;
    for (int i = 0; i < 20000; i++) { if (last >= 0) close(last); last = raw_send(fd, NULL, 0, 0); }
    await(last);
    return 0;
}

static int kernel(void) {
    const int fd = raw_open();
    uint32_t *at = raw_memory(fd, 0, 65536, PROT_READ | PROT_WRITE);
    int pipes[2];
    if (!at || pipe(pipes)) { perror("memory"); return 3; }
    at[0] = 1;
    if (write(pipes[1], at, 4096) != 4096) { perror("too early"); return 3; }
    const uint32_t wrong[4] = {0xffffffff, 0, 0, 0};
    await(raw_send(fd, wrong, sizeof wrong, 0));
    if (write(pipes[1], at, 4096) >= 0) { puts("it is still there"); return 1; }
    printf("write: %s\n", strerror(errno));
    if (read(pipes[0], at, 4096) >= 0) { puts("it is still there"); return 1; }
    return 0;
}

static int jump(void) {
    uint32_t *code = raw_memory(raw_open(), 0, 16384, PROT_READ | PROT_WRITE | PROT_EXEC);
    if (!code) { perror("memory"); return 3; }
    code[0] = 0xd65f03c0; // ret
    __builtin___clear_cache((char *)code, (char *)code + 4);
    printf("wrote %x\n", code[0]);
    fflush(stdout);
    ((void (*)(void))code)();
    puts("it ran");
    return 1;
}

int main(int argc, char **argv) {
    const char *what = argc > 1 ? argv[1] : "info";
    setvbuf(stdout, NULL, _IOLBF, 0);
    if (!strcmp(what, "jump")) return jump();
    if (!strcmp(what, "nonsense")) return nonsense(atoi(argv[2]));
    if (!strcmp(what, "flood")) return flood();
    if (!strcmp(what, "kernel")) return kernel();
    if (!strcmp(what, "crowd")) {
        for (int i = 0, n = atoi(argv[2]); i < n; i++) { open_gpu(); printf("open %d\n", i + 1); }
        return 0;
    }
    const double start = now();
    open_gpu();
    if (!strcmp(what, "info")) {
        VkPhysicalDeviceDriverProperties d = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DRIVER_PROPERTIES};
        VkPhysicalDeviceProperties2 p = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, .pNext = &d};
        VK(vkGetPhysicalDeviceProperties2)(physical, &p);
        VkPhysicalDeviceVulkan12Features f = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_FEATURES};
        VkPhysicalDeviceFeatures2 f2 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2, .pNext = &f};
        VK(vkGetPhysicalDeviceFeatures2)(physical, &f2);
        VkPhysicalDeviceMemoryProperties m;
        VK(vkGetPhysicalDeviceMemoryProperties)(physical, &m);
        printf("deviceName = %s\ndriverName = %s\ndriverInfo = %s\nbufferDeviceAddress = %u\nheap = %llu MiB\nopened in %.0f ms\n", p.properties.deviceName, d.driverName, d.driverInfo, f.bufferDeviceAddress,
            (unsigned long long)(m.memoryHeaps[0].size >> 20), (now() - start) * 1e3);
        return 0;
    }
    make_commands();
    if (!strcmp(what, "hog")) {
        const uint64_t size = strtoull(argv[2], NULL, 10) << 20;
        const char *how = argc > 3 ? argv[3] : "";
        const int map = !strcmp(how, "map"), fill = !strcmp(how, "fill");
        uint64_t n = 0;
        VkResult r;
        for (;; n++) {
            struct buffer b;
            if ((r = make_buffer(&b, size, map ? shared_type : private_type, map))) break;
            if (map) for (uint64_t i = 0; i < size / 4; i += 4096) b.at[i] = 1;
            if (fill) { begin(); VK(vkCmdFillBuffer)(commands, b.buffer, 0, VK_WHOLE_SIZE, 7); finish(); }
            printf("%llu MiB\n", (unsigned long long)((n + 1) * size >> 20));
        }
        printf("refused after %llu MiB: %d%s\n", (unsigned long long)(n * size >> 20), r, r == VK_ERROR_OUT_OF_DEVICE_MEMORY ? " VK_ERROR_OUT_OF_DEVICE_MEMORY" : "");
        if (argc > 4) sleep((unsigned)atoi(argv[4]));
        return r == VK_ERROR_OUT_OF_DEVICE_MEMORY ? 0 : 3;
    }
    if (!strcmp(what, "backlog")) {
        struct buffer work, flag;
        MUST_MAKE(&work, 256ull << 20, private_type, 0);
        MUST_MAKE(&flag, 4096, shared_type, 1);
        flag.at[0] = 0;
        // How often the GPU can fill the memory in two seconds. It gets faster only once it has something to do.
        int often = 20;
        for (double took = 0; took < 1;) {
            const double before = now();
            fill(work.buffer, often, 0);
            finish();
            took = now() - before;
            often = (int)(often * 2 / took);
        }
        const int parts = atoi(argv[2]) / 2;
        // The same commands each time. None of them has a fence, and nor has the last one, which sets the flag.
        fill(work.buffer, often, VK_COMMAND_BUFFER_USAGE_SIMULTANEOUS_USE_BIT);
        MUST(vkEndCommandBuffer, commands);
        const double first = now();
        for (int i = 0; i < parts; i++) enqueue(commands, VK_NULL_HANDLE);
        make_commands();
        fill(flag.buffer, 1, 0);
        submit(VK_NULL_HANDLE);
        printf("%d parts of %d after %.1f s\n", parts, often, now() - first);
        while (!*(volatile uint32_t *)&flag.at[0] && now() - first < 120) usleep(100000);
        printf("all done: %u, after %.0f s\n", flag.at[0], now() - first);
        return !flag.at[0];
    }
    if (!strcmp(what, "hoard")) {
        const uint64_t size = strtoull(argv[2], NULL, 10) << 20;
        const pid_t parent = getpid();
        pid_t child[1000];
        uint64_t n = 0;
        VkResult r = 0;
        for (; n < 1000; n++) {
            struct buffer b;
            if ((r = make_buffer(&b, size, shared_type, 1))) break;
            for (uint64_t i = 0; i < size / 4; i += 4096) b.at[i] = 1;
            if ((child[n] = fork()) == 0) {
                // Not longer than the program, also if that has ended already.
                prctl(PR_SET_PDEATHSIG, SIGKILL);
                if (getppid() == parent) pause();
                _exit(0);
            }
            if (child[n] < 0) { perror("fork"); break; }
            VK(vkDestroyBuffer)(device, b.buffer, NULL);
            VK(vkFreeMemory)(device, b.memory, NULL);
        }
        printf("refused after %llu MiB: %d\n", (unsigned long long)(n * size >> 20), r);
        struct buffer b;
        printf("and only for the GPU: %d\n", make_buffer(&b, size, private_type, 0));
        for (uint64_t i = 0; i < n; i++) { kill(child[i], SIGKILL); waitpid(child[i], NULL, 0); }
        // Linux gives it back a moment later.
        for (int i = 0; i < 100 && (r = make_buffer(&b, size, private_type, 0)); i++) usleep(20000);
        printf("and later: %d\n", r);
        return 0;
    }
    if (!strcmp(what, "clutter")) {
        // Objects without memory of the GPU. All that they need is in the process on the Mac.
        const VkDescriptorPoolSize size = {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 100000};
        const VkDescriptorPoolCreateInfo info = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, .maxSets = 100000, .poolSizeCount = 1, .pPoolSizes = &size};
        for (int i = 1; i <= 100000; i++) {
            VkDescriptorPool pool;
            const VkResult r = VK(vkCreateDescriptorPool)(device, &info, NULL, &pool);
            if (r) { printf("refused after %d: %d\n", i, r); return 0; }
            if (i % 10 == 0) printf("%d pools\n", i);
        }
        return 0;
    }
    if (!strcmp(what, "endless")) {
        make_job(endless_spv, sizeof endless_spv, 65536);
        // It would end if there was a 1.
        memset(in.at, 0, 4 * 65536);
        puts("begins");
        if (argc > 2) {
            record(1, 1024);
            submit(VK_NULL_HANDLE);
            // Whoever looks at the memory of the GPU after that hears it.
            for (int i = 0; i < 600; i++) { usleep(100000); (void)*(volatile uint32_t *)&out.at[0]; }
            puts("nothing has happened for 60 s");
            return 1;
        }
        dispatch(1, 1024);
        const uint32_t first = out.at[0]; // who takes this for a result is wrong
        printf("it came back after %.1f s with %u\n", now() - start, first);
        return 1;
    }
    const uint64_t rounds = !strcmp(what, "work") ? UINT64_MAX : strtoull(argv[2], NULL, 10);
    const char *name = rounds == UINT64_MAX && argc > 2 ? argv[2] : "";
    const uint32_t values = argc > 3 ? (uint32_t)strtoul(argv[3], NULL, 10) : 1024;
    make_job(mix_spv, sizeof mix_spv, values);
    uint64_t wrong = 0;
    const double first = now();
    for (uint64_t i = 0; i < rounds; i++) {
        wrong += one_round((uint32_t)i * 2654435769u + (uint32_t)getpid(), values);
        if (rounds == UINT64_MAX && i % 100 == 99) printf("%s%llu rounds, %llu wrong\n", name, (unsigned long long)i + 1, (unsigned long long)wrong);
    }
    printf("%llu rounds of %u values, %llu wrong, %.1f us each\n", (unsigned long long)rounds, values, (unsigned long long)wrong, (now() - first) * 1e6 / (double)rounds);
    return wrong != 0;
}

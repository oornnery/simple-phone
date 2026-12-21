// Use after free in PJSUA2: the EOF callback of a deleted AudioMediaPlayer.
//
// AudioMediaPlayer::createPlayer() registers eof_cb with `this`, and
// ~AudioMediaPlayer() never takes it back. The conference bridge removes the
// port later, from its clock, so a looping WAV can still reach its end after
// the player is gone: eof_cb then calls onEof2() on freed memory.
// PJSIP 2.18 fixed it (pjsip/pjproject#5045): this program checks a new version.
//
// operator delete below fills the memory instead of giving it back, so the
// late callback crashes every time instead of now and then.
//
//   g++ -O1 scripts/player_eof.cpp -o player_eof $(PKG_CONFIG_PATH=build/pjsip/lib/pkgconfig pkg-config --cflags --libs --static libpjproject)
#include <pjsua2.hpp>
#include <cstdio>
#include <cstdlib>
#include <cstring>

struct Player : pj::AudioMediaPlayer {
    static void operator delete(void *memory)
    {
        std::memset(memory, 0, sizeof(Player));  // leaked on purpose
    }
};

static void write_wav(const char *path)  // 20 ms of silence, 16 kHz mono
{
    const unsigned rate = 16000, size = rate / 50 * 2;
    unsigned char header[44] = {0};
    auto u32 = [&](int at, unsigned v) { std::memcpy(header + at, &v, 4); };
    auto u16 = [&](int at, unsigned short v) { std::memcpy(header + at, &v, 2); };
    std::memcpy(header, "RIFF", 4); u32(4, 36 + size);
    std::memcpy(header + 8, "WAVEfmt ", 8); u32(16, 16);
    u16(20, 1); u16(22, 1); u32(24, rate); u32(28, rate * 2); u16(32, 2); u16(34, 16);
    std::memcpy(header + 36, "data", 4); u32(40, size);
    FILE *file = std::fopen(path, "wb");
    std::fwrite(header, 1, sizeof(header), file);
    for (unsigned i = 0; i < size; ++i)
        std::fputc(0, file);
    std::fclose(file);
}

int main(int argc, char **argv)
{
    const char *path = argc > 1 ? argv[1] : "/tmp/player_eof.wav";
    write_wav(path);
    pj::Endpoint ep;
    pj::EpConfig config;
    config.logConfig.level = config.logConfig.consoleLevel = 0;
    ep.libCreate();
    ep.libInit(config);
    ep.libStart();
    ep.audDevManager().setNullDev();
    for (int i = 0; i < 3000; ++i) {
        Player *player = new Player;
        player->createPlayer(path);
        player->startTransmit(ep.audDevManager().getPlaybackDevMedia());
        pj_thread_sleep(25 + i % 20);
        delete player;
        pj_thread_sleep(5);
        std::printf("\rplayer %d deleted", i + 1);
        std::fflush(stdout);
    }
    std::puts("\nno crash");
    ep.libDestroy();
}

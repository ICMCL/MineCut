package minecut;

import com.moulberry.flashback.Flashback;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.UUID;
import net.fabricmc.api.ClientModInitializer;
import net.minecraft.client.Minecraft;
import net.minecraft.sounds.SoundSource;

/** Local, replay-only equivalent of Flashback's Player List > Spectate. */
public class Spectate implements ClientModInitializer {
    public void onInitializeClient() {
        Path folder = Path.of(System.getProperty("minecut.queue"));
        Thread.ofPlatform().daemon().name("minecut-spectate").start(() -> {
            Path request = folder.resolve("request");
            while (!Thread.currentThread().isInterrupted()) {
                try {
                    Thread.sleep(100);
                    if (!Files.exists(request)) continue;
                    String target = Files.readString(request).strip();
                    Files.delete(request);
                    Minecraft mc = Minecraft.getInstance();
                    String result = mc.submit(() -> handle(mc, target)).get();
                    Files.writeString(folder.resolve("reply"), result);
                } catch (InterruptedException stop) {
                    return;
                } catch (Exception e) {
                    e.printStackTrace();
                }
            }
        });
    }

    private String handle(Minecraft mc, String target) {
        if (!Flashback.isInReplay() || Flashback.isExporting() ||
            mc.level == null || mc.getConnection() == null) return "unavailable";
        if (target.equals("status")) {
            var player = Flashback.getSpectatingPlayer();
            return player == null ? "free" : player.getUUID().toString();
        }
        if (target.equals("free")) {
            mc.getConnection().sendCommand("spectate");
        } else {
            UUID id = UUID.fromString(target);
            if (mc.level.getPlayerByUUID(id) == null) return "missing";
            mc.getConnection().sendCommand("spectate " + id);
        }
        mc.options.getSoundSourceOptionInstance(SoundSource.MUSIC).set(0.0);
        mc.options.pauseOnLostFocus = false;
        return "sent";
    }
}

# Reconfigure Devices
Click on `Configure` (1) a menu will show up (2) Choose `Reconfigure existing device`
{ .annotate }

1. ![](../images/configure.png)
2. ![](../images/options.png)


The `Reconfigure existing device` (1) operates similarly to the _`Add Device`_ steps, but it allows you to modify existing entities or add new ones
{.annotate}

1. ![](../images/opt_reconfigure_device.png)

#### Delete entities
You can delete the entity by uncheck the entity you want to remove on `reconfigure device step`

![](../images/opt_reconfigure_device_entity_check.png)

## Allow control without status

Some devices accept commands even when they fail to answer the initial status
request. In **LocalTuya > Configure > Allow control without status**, select
the affected product types. This applies to all devices with the same product
key. Clear the selection to restore the default behaviour.

If the connection stays open, Home Assistant can send commands from controls
and automations. LocalTuya skips state restoration on that connection and
discards commands left over from previous connections. A cover can show its
last known position or an unknown position until it reports. Timed positioning
requires a known starting position. A missing position does not mean closed.

Before the first report, covers can use the command format from saved state
or discovery. If neither is available, check the configured command set.
For example, select **FZ, ZZ and STOP** for a motor that requires uppercase
commands. No command is sent to detect the format.

The fallback accepts a timeout, an explicit query rejection or a valid empty
datapoint map. A malformed reply fails the connection attempt. A timeout can
also mean the local key is wrong. Availability alone does not confirm that
the device accepted a command.

This option is off by default. It excludes sub-devices and devices with a
configured sleep time. It cannot help devices that are offline.

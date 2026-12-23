# Example with made-up conversations

Part 1 is what the local model writes and you review. Part 2 is the topic page an organizing AI builds from two summaries.

---

# Part 1: cleaned summary

## Mossgate Fern Controller

The Mossgate fern controller was updated to address excessive watering caused by a sensor reading an air gap rather than soil moisture. A new rule was implemented to trust the wetter sensor when readings differ by more than 25 points, and the device was configured to upload logs once daily to conserve battery power. The system now uses a red lamp for alerts instead of text messages, and the battery voltage was observed to drop from 12.6 to 11.8 volts over nine days.

### Problem and Sensor Analysis

The ferns at Mossgate were getting soaked because the controller triggered watering every 40 minutes despite the soil being wet. Sensor F1 reported a value of 61 while Sensor F2 reported 12, leading to an average of 36.5 which fell below the 60 percent threshold. The AI noted that F2 was within the 5 to 95 range, so the filter did not reject the low reading, but suggested that the sensor might have lost contact with the soil.

Upon pushing Sensor F2 deeper into the soil, the reading increased to 58, confirming that the initial low value was caused by an air gap. The AI proposed a rule to compare the two sensors and trust the wetter one if they differ by more than 25 points, flagging a fault if the discrepancy is significant. You decided to add this 25 point rule to the logic to prevent future false watering triggers.

### Power Management and Constraints

The battery voltage dropped from 12.6 to 11.8 volts in nine days, indicating approximately 70 percent usage on the small lead acid battery. The AI suggested that the ESP32 was likely not sleeping because the wifi radio draws 80 to 160 milliamps while connected, and recommended connecting once a day to upload the log and sleeping otherwise. A 10 watt solar panel was suggested to cover the valves, but you decided against it because the shed is in shade all day.

You confirmed that a once a day upload schedule is acceptable given the lack of sunlight for solar charging. For system alerts, you chose to use the red lamp rather than text messages to notify you of issues. This configuration balances the need for monitoring with the physical constraints of the shed's location and your preference for specific alert types.

### Also mentioned

In the original: “The battery also dropped from 12.6 to 11.8 volts in 9 days.”

---

# Part 2: topic page

## Mossgate

Mossgate is the watering controller you are building for your 3 by 5 meter greenhouse, with tomatoes on the left and ferns on the right. The goal is unattended watering for up to 12 days, powered only by the 12 volt battery in the shed.

By April 2026 it was running and watering on its own. The first real fault, constantly soaked ferns, was traced to an air gap around one sensor.

### Hardware

You decided on an ESP32. A resistive soil sensor you tried earlier turned green within six weeks, and the AI suggested capacitive ones. There are two zones. The AI proposed averaging two sensors per zone, with tomatoes starting at 35 percent and ferns at 60 percent.

### Safety

You want a 4 minute watering cap in hardware as well as software, because you don't trust your own code. The AI suggested a 555 timer on the pump relay, plus a flow meter that cuts the pump if water keeps flowing for 10 seconds after closing.

### The overwatered ferns

Sensor F2 read 12 while F1 read 61, which pulled the average down to 36.5 and triggered watering every 40 minutes. Pushing F2 deeper brought it to 58. You chose to add a rule: if the two differ by more than 25 points, trust the wetter one and flag a fault.

### Power

The battery fell from 12.6 to 11.8 volts in 9 days. The AI's explanation was that the wifi radio kept the ESP32 awake. You accepted uploading the log once a day. You ruled out a solar panel because the shed is in shade all day.

### Alerts

In March you had not decided between text messages and a lamp. In April you chose the red lamp.

### Sources

- Mossgate Greenhouse Watering Controller (summary)
- Mossgate Fern Controller (summary)

import SwiftUI
import MimonitorPresetCore

struct PictureView: View {
    @EnvironmentObject var state: AppState

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                PageHeader(title: "画面设置") { state.forceRefreshPage("picture") }

                if state.presetConfiguration.applicationIncomplete {
                    Text("上次预设未完整应用。请到「预设模式」重新应用或返回无预设，确认前不会自动保存混合参数。")
                        .font(.callout).foregroundColor(.orange)
                }
                if state.activePresetID != nil {
                    SectionCard(title: state.activePresetBannerText) {
                        HStack {
                            Text("HDR/FreeSync 记忆与模式跟随已暂停。")
                                .font(.callout).foregroundColor(.secondary)
                            Spacer()
                            Button("管理预设") { state.requestedPage = .presets }
                        }
                    }
                }

                // 画面模式
                SectionCard(title: "画面模式",
                            warning: state.isSyncItemExcluded("picture_mode")
                                ? "多屏同步中，画面模式未纳入同步列表，将仅在本机生效" : nil) {
                    VStack(alignment: .leading, spacing: 10) {
                        HStack(spacing: 10) {
                            SegmentedOptionPicker(
                                options: modeOptions,
                                selectedValue: state.selectedModeButtonValue,
                                onSelect: { value in
                                    // 不匹配时的占位项只用来显示当前 id，点了不写设备
                                    guard [14, 10, 9].contains(value) else { return }
                                    state.setMode(value)
                                }
                            )
                            .frame(maxWidth: .infinity)
                            Button("恢复默认") { state.resetCurrentMode() }
                        }

                        HStack(spacing: 10) {
                            Text(state.pictureModeHint)
                                .font(.callout)
                                .foregroundColor(.secondary)
                            Spacer(minLength: 0)
                            // 自动调整亮度（光感）：状态以 MTK 侧回读为准（见 applyJniOverrides）
                            Toggle("自动调整亮度", isOn: Binding(
                                get: { state.intValue("tv_picture_light_sensor", default: 0) == 1 },
                                set: { state.setLightSensor($0) }
                            ))
                            .toggleStyle(.switch)
                        }

                        Divider()

                        HStack(alignment: .center, spacing: 12) {
                            VStack(alignment: .leading, spacing: 3) {
                                Text(state.memoriesSuspendedByPreset
                                     ? "HDR 切换时保持当前画面模式（当前已使用预设，不允许启用记忆）"
                                     : "HDR 切换时保持当前画面模式")
                                    .font(.body)
                                Text("开关 HDR 时自动保持对应的画面模式（标准、游戏、电影），避免显示器跳回上次使用的 HDR 模式。")
                                    .font(.caption)
                                    .foregroundColor(.secondary)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            Spacer(minLength: 0)
                            Toggle("", isOn: Binding(
                                get: { state.hdrPictureModeFollowEnabled },
                                set: { state.toggleHdrPictureModeFollow($0) }
                            ))
                            .labelsHidden()
                            .toggleStyle(.switch)
                            .disabled(state.memoriesSuspendedByPreset)
                        }
                    }
                }

                // 滑条
                SliderRow(title: "背光", range: 1...100, trackRange: 0...100,
                          externalValue: state.intValue("picture_backlight", default: 50),
                          syncWarning: state.isSyncItemExcluded("backlight")) { v in
                    state.setPictureSlider(title: "背光", value: v,
                                           jniKey: "g_disp__disp_back_light",
                                           settingsKeys: ["picture_backlight", "xiaomi_picture_backlight"],
                                           syncItem: "backlight")
                }
                SliderRow(title: "黑色级别", range: 0...100,
                          externalValue: state.intValue("picture_brightness", default: 50),
                          syncWarning: state.isSyncItemExcluded("black_level")) { v in
                    state.setPictureSlider(title: "黑色级别", value: v, jniKey: nil,
                                           settingsKeys: ["picture_brightness"], syncItem: "black_level")
                }
                SliderRow(title: "对比度", range: 0...100,
                          externalValue: state.intValue("picture_contrast", default: 50),
                          syncWarning: state.isSyncItemExcluded("contrast")) { v in
                    state.setPictureSlider(title: "对比度", value: v, jniKey: nil,
                                           settingsKeys: ["picture_contrast"], syncItem: "contrast")
                }
                SliderRow(title: "饱和度", range: 0...100,
                          externalValue: state.intValue("picture_saturation", default: 50),
                          syncWarning: state.isSyncItemExcluded("saturation")) { v in
                    state.setPictureSlider(title: "饱和度", value: v, jniKey: nil,
                                           settingsKeys: ["picture_saturation"], syncItem: "saturation")
                }
                SliderRow(title: "色调", range: 0...100,
                          externalValue: state.intValue("picture_hue", default: 50),
                          syncWarning: state.isSyncItemExcluded("hue")) { v in
                    state.setPictureSlider(title: "色调", value: v, jniKey: nil,
                                           settingsKeys: ["picture_hue"], syncItem: "hue")
                }
                SliderRow(title: "锐度", range: 0...100,
                          externalValue: state.intValue("picture_sharpness", default: 50),
                          syncWarning: state.isSyncItemExcluded("sharpness")) { v in
                    state.setPictureSlider(title: "锐度", value: v, jniKey: nil,
                                           settingsKeys: ["picture_sharpness"], syncItem: "sharpness")
                }

                // 色温
                ButtonGroupSection(title: "色温", options: OptionLists.colorTemp,
                                   selectedValue: state.intValue("picture_color_temperature", default: 1),
                                   syncWarning: state.isSyncItemExcluded("color_temperature")
                                       ? "多屏同步中，色温未纳入同步列表，将仅在本机生效" : nil) { v in
                    state.setColorTemp(v)
                }

                // 自定义色温才显示增益
                if state.isCustomColorTemp {
                    SliderRow(title: "红色增益", range: 524...1524,
                              externalValue: state.intValue("picture_red_gain", default: 1024),
                              syncWarning: state.isSyncItemExcluded("color_gain")) { v in
                        state.setColorGain(title: "红色增益", settingsKey: "picture_red_gain",
                                           jniKey: "g_video__clr_gain_r", value: v)
                    }
                    SliderRow(title: "绿色增益", range: 524...1524,
                              externalValue: state.intValue("picture_green_gain", default: 1024),
                              syncWarning: state.isSyncItemExcluded("color_gain")) { v in
                        state.setColorGain(title: "绿色增益", settingsKey: "picture_green_gain",
                                           jniKey: "g_video__clr_gain_g", value: v)
                    }
                    SliderRow(title: "蓝色增益", range: 524...1524,
                              externalValue: state.intValue("picture_blue_gain", default: 1024),
                              syncWarning: state.isSyncItemExcluded("color_gain")) { v in
                        state.setColorGain(title: "蓝色增益", settingsKey: "picture_blue_gain",
                                           jniKey: "g_video__clr_gain_b", value: v)
                    }
                }

                ButtonGroupSection(title: "精密控光", options: OptionLists.localDimming,
                                   selectedValue: state.intValue("picture_local_dimming", default: 3),
                                   syncWarning: state.isSyncItemExcluded("local_dimming")
                                       ? "多屏同步中，精密控光未纳入同步列表，将仅在本机生效" : nil) { v in
                    state.setLocalDimming(v)
                }

                // 只在部分画面模式下存在这一项；SDR 模式（如标准/电影）下原版会隐藏
                if state.showHdrToneMapping {
                    ButtonGroupSection(title: "HDR 色调映射", options: OptionLists.hdrToneMapping,
                                       selectedValue: state.intValue("settings_display_hdr_color_tone", default: 0)) { v in
                        state.setHdrToneMapping(v)
                    }
                }

                ButtonGroupSection(title: "动态清晰度", options: OptionLists.dynamicDefinition,
                                   selectedValue: state.intValue("picture_dynamic_definition", default: 0)) { v in
                    state.setDynamicDefinition(v)
                }

                ButtonGroupSection(title: "灰阶响应时间", options: OptionLists.responseTime,
                                   selectedValue: state.intValue("picture_response_time", default: 1)) { v in
                    state.setResponseTime(v)
                }

                ButtonGroupSection(title: "色域", options: OptionLists.gamut,
                                   selectedValue: state.intValue("tv_picture_advanced_video_color_space", default: 0)) { v in
                    state.setGamut(v)
                }

                ButtonGroupSection(title: "运动补偿", options: OptionLists.memc,
                                   selectedValue: state.intValue(MemcSupport.primarySettingKey, default: 0),
                                   hint: "仅支持电影/游戏等非标准模式；需关闭 FreeSync、320Hz/DLG 且输入信号 ≤ 120Hz 时生效") { v in
                    state.setMemc(v)
                }
            }
            .padding(30)
        }
        .disabled(state.presetConfiguration.applicationIncomplete)
        .onAppear { state.refreshPage("picture") }
        .loadingOverlay(state.loadingPages.contains("picture"))
    }

    /// 标准 / 游戏 / 电影，外加一个「当前模式不在列表里」的占位项。
    /// 占位项只用于把设备当前 id 显示出来，不参与写回。
    private var modeOptions: [Option] {
        var options = [14, 10, 9].map {
            Option(label: RegisterMap.modeNames[$0] ?? "\($0)", value: $0)
        }
        let current = state.selectedModeButtonValue
        if current > 0 && !options.contains(where: { $0.value == current }) {
            options.append(Option(label: "\(current)（不匹配）", value: current))
        }
        return options
    }
}

# Installation steps
- Install Nvidia driver (headless/server version), e.g. `sudo apt install nvidia-driver-620-server-open`\
  The version is only an example: check which driver branch is recommended for the target system's GPU and OS first,
  e.g. with `sudo ubuntu-drivers list --gpgpu` (or `apt-cache search --names-only '^nvidia-driver-[0-9]+-server'`).
  Recent branches only support Turing (RTX 20xx / T4) and newer GPUs and only ship the open kernel modules (`-open`);
  older GPUs need an older branch.
- Install nvidia-container-toolkit
    ```sh
    curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg \
    && curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list | \
        sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' | \
        sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list \
    && \
        sudo apt-get update && sudo apt-get install -y nvidia-container-toolkit
    ```
- Reboot (or at least load the Nvidia driver and restart K3s)\
  K3s detects the nvidia runtime on startup. Verify with `grep nvidia /var/lib/rancher/k3s/agent/etc/containerd/config.toml`
- Check that the runtimeClass "nvidia" exists (recent K3s versions create it automatically)
    ```sh
    kubectl get runtimeclass nvidia
    ```
    Only if it is missing (older K3s versions), create it manually:
    ```sh
    kubectl apply -f nvidia.runtime-class.yaml
    ```
- Label the GPU node(s)\
  The device-plugin DaemonSet only schedules on nodes with this label (or on nodes labeled by Node Feature Discovery,
  which we don't use). Without it, the DaemonSet has no pods and the node has no `nvidia.com/gpu` resource.
    ```sh
    kubectl label node <gpu-node> nvidia.com/gpu.present=true
    ```
- Install nvidia-device-plugin (and enable CUDA time slicing)
    ```sh
    helm repo add nvdp https://nvidia.github.io/k8s-device-plugin
    helm repo update
    helm upgrade --install nvdp nvdp/nvidia-device-plugin \
        --namespace nvidia-device-plugin --create-namespace \
        --version 0.20.2 -f nvidia-device-plugin.values.yaml
    ```
    Verify: `kubectl describe node <gpu-node> | grep nvidia.com/gpu` should show `nvidia.com/gpu: <number of GPUs × 10>` (time slicing replicas are per physical GPU, e.g. 20 for two GPUs)
- Disable upgrades for nvidia driver components (fill in the correct nvidia driver version from above)
    ```sh
    sudo apt-mark hold nvidia-driver-620-server-open \
        nvidia-container-toolkit nvidia-container-toolkit-base \
        libnvidia-container1 libnvidia-container-tools
    ```
- Optional: Test the setup (Job running a CUDA vector-add sample in 5 parallel pods on the time-sliced GPU)
    ```sh
    kubectl apply -f demo.yaml
    kubectl wait --for=condition=complete job/nvidia-test --timeout=120s
    kubectl logs -l app=nvidia-test   # should print "Test PASSED" 5 times
    ```
    The Job deletes itself (including its pods and logs) 2 minutes after it finishes.

# Sources
- K3s instructions for NVIDIA setup (https://docs.k3s.io/advanced#nvidia-container-runtime-support)
- NVIDIA container toolkit install guide (https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
- NVIDIA device plugin incl. time slicing config (https://github.com/NVIDIA/k8s-device-plugin)

# Gotchas
- The nvidia container runtime has to be used by every pod that wants to use the GPU. Either
    - set `runtimeClassName: nvidia` on the pod (current approach, also used in `nvidia-device-plugin.values.yaml`), or
    - make it the node's default runtime by adding `default-runtime: nvidia` to `/etc/rancher/k3s/config.yaml` (or `--default-runtime nvidia`) and restarting K3s. Then `runtimeClassName` is not needed anymore, but all pods on that node run through the nvidia runtime (usually harmless).
- Fabric Manager (mentioned in the K3s docs) is only needed for NVSwitch-based multi-GPU systems (HGX/DGX), not for regular PCIe GPUs.
- Alternative: The NVIDIA GPU Operator can manage driver, toolkit and device plugin in-cluster. For a few nodes with host-installed drivers it adds more complexity than it saves (and needs K3s-specific containerd paths), so we don't use it.

# Possible simplification (not done yet)
As long as we only run a few GPU workloads that we fully control, the device plugin is probably not needed at all.
Time slicing does not add any isolation; it only lets Kubernetes hand out each GPU multiple times. GPU sharing works the same without it.
Instead, each GPU pod would set `runtimeClassName: nvidia` and choose its GPU(s) directly via the env var
`NVIDIA_VISIBLE_DEVICES` (GPU UUID from `nvidia-smi -L`, or `all`), without requesting `nvidia.com/gpu`.
This would also allow pinning workloads to a specific GPU, which the device plugin can't do.
Downsides: The scheduler doesn't know about GPUs anymore (no GPU accounting, pods need a `nodeSelector` on multi-node clusters),
and any pod using the nvidia runtime can access any GPU.
Switching would require adapting the GPU workloads (e.g. the helm charts), so it is postponed for now.

#
# MIT License
#
# (C) Copyright [2026] Hewlett Packard Enterprise Development LP
#
# Permission is hereby granted, free of charge, to any person obtaining a
# copy of this software and associated documentation files (the "Software"),
# to deal in the Software without restriction, including without limitation
# the rights to use, copy, modify, merge, publish, distribute, sublicense,
# and/or sell copies of the Software, and to permit persons to whom the
# Software is furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included
# in all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL
# THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR
# OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE,
# ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR
# OTHER DEALINGS IN THE SOFTWARE.

# Internal Network (private VPC) Cloud NAT

Virtual Blades in the GCP implementation of vTDS have no external IP
interfaces unless their class sets `public_ip` to `true`. Blades
without external interfaces reach the outside world through a Cloud
NAT (and its Cloud Router) attached to the Blade Interconnect's VPC.
Access to blades is always through IAP tunneling, never through the
NAT.

The template for creating the Cloud Router and NAT is contained in the
`deploy` sub-directory here. The `terragrunt.hcl` file contained there
is a Jinja template filled out by the vTDS layer implementation using
`network_name`, `router_name` and `nat_name` derived from the Blade
Interconnect class. The NAT is always deployed, and the Virtual Blade
instances depend on it so that it exists before they start and is
removed after they are removed.

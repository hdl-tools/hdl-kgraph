// #252 negatives: the rename must not hide a crossing. Each `rn_*` module
// reports its clk_a -> clk_b reset crossing.

// The renamed net has a second real driver: a combinational bypass that
// drives it straight from the clk_a register.
module rn_bypass (input logic clk_a, clk_b, req, byp, input logic [7:0] d,
                  output logic [7:0] q);
  logic soft_q; always_ff @(posedge clk_a) soft_q <= req;
  logic s1, s2;
  always_ff @(posedge clk_b or negedge soft_q)
    if (!soft_q) begin s1 <= 0; s2 <= 0; end
    else         begin s1 <= 1; s2 <= s1; end
  logic rst_n;
  always_comb if (byp) rst_n = soft_q; else rst_n = s2;
  always_ff @(posedge clk_b or negedge rst_n) if (!rst_n) q <= 0; else q <= d;
endmodule

// Two renames onto one net: the second joins a clk_a register to it.
module rn_two (input logic clk_a, clk_b, req, input logic [7:0] d, output logic [7:0] q);
  logic soft_q; always_ff @(posedge clk_a) soft_q <= req;
  logic alt_q; always_ff @(posedge clk_a) alt_q <= req;
  logic s1, s2;
  always_ff @(posedge clk_b or negedge soft_q)
    if (!soft_q) begin s1 <= 0; s2 <= 0; end
    else         begin s1 <= 1; s2 <= s1; end
  logic rst_n; assign rst_n = s2; assign rst_n = alt_q;
  always_ff @(posedge clk_b or negedge rst_n) if (!rst_n) q <= 0; else q <= d;
endmodule

// A single stage, renamed: no synchronizer.
module rn_one (input logic clk_a, clk_b, req, input logic [7:0] d, output logic [7:0] q);
  logic soft_q; always_ff @(posedge clk_a) soft_q <= req;
  logic s1;
  always_ff @(posedge clk_b or negedge soft_q)
    if (!soft_q) s1 <= 0;
    else         s1 <= 1;
  logic rst_n; assign rst_n = s1;
  always_ff @(posedge clk_b or negedge rst_n) if (!rst_n) q <= 0; else q <= d;
endmodule

// Two renames onto one net: the second joins an input port to it.
module rn_port (input logic clk_a, clk_b, req, scan_rst_n, input logic [7:0] d,
                output logic [7:0] q);
  logic soft_q; always_ff @(posedge clk_a) soft_q <= req;
  logic s1, s2;
  always_ff @(posedge clk_b or negedge soft_q)
    if (!soft_q) begin s1 <= 0; s2 <= 0; end
    else         begin s1 <= 1; s2 <= s1; end
  logic rst_n; assign rst_n = s2; assign rst_n = scan_rst_n;
  always_ff @(posedge clk_b or negedge rst_n) if (!rst_n) q <= 0; else q <= d;
endmodule

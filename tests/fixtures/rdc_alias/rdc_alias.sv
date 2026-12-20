// #252: a two-flop reset synchronizer whose last stage is renamed by a plain
// `assign` (`assign rst_n = s2;`). The rename joins both names in one net
// whose drivers include the assign; it must not cost the net its stage.
// Every `ra_*` module below is synchronized: no reset-domain crossing.

// The last stage used directly.
module ra_direct (input logic clk_a, clk_b, req, input logic [7:0] d, output logic [7:0] q);
  logic soft_q; always_ff @(posedge clk_a) soft_q <= req;
  logic s1, s2;
  always_ff @(posedge clk_b or negedge soft_q)
    if (!soft_q) begin s1 <= 0; s2 <= 0; end
    else         begin s1 <= 1; s2 <= s1; end
  always_ff @(posedge clk_b or negedge s2) if (!s2) q <= 0; else q <= d;
endmodule

// The last stage itself named rst_n.
module ra_named (input logic clk_a, clk_b, req, input logic [7:0] d, output logic [7:0] q);
  logic soft_q; always_ff @(posedge clk_a) soft_q <= req;
  logic s1, rst_n;
  always_ff @(posedge clk_b or negedge soft_q)
    if (!soft_q) begin s1 <= 0; rst_n <= 0; end
    else         begin s1 <= 1; rst_n <= s1; end
  always_ff @(posedge clk_b or negedge rst_n) if (!rst_n) q <= 0; else q <= d;
endmodule

// A chain of renames, the second onto an output port.
module ra_chain (input logic clk_a, clk_b, req, input logic [7:0] d, output logic [7:0] q,
                 output logic rst_o);
  logic soft_q; always_ff @(posedge clk_a) soft_q <= req;
  logic s1, s2;
  always_ff @(posedge clk_b or negedge soft_q)
    if (!soft_q) begin s1 <= 0; s2 <= 0; end
    else         begin s1 <= 1; s2 <= s1; end
  logic rst_n; assign rst_n = s2; assign rst_o = rst_n;
  always_ff @(posedge clk_b or negedge rst_o) if (!rst_o) q <= 0; else q <= d;
endmodule

// Logic in the assign: a separate net, recognized before #252.
module ra_and (input logic clk_a, clk_b, req, m, input logic [7:0] d, output logic [7:0] q);
  logic soft_q; always_ff @(posedge clk_a) soft_q <= req;
  logic s1, s2;
  always_ff @(posedge clk_b or negedge soft_q)
    if (!soft_q) begin s1 <= 0; s2 <= 0; end
    else         begin s1 <= 1; s2 <= s1; end
  logic rst_n; assign rst_n = s2 & m;
  always_ff @(posedge clk_b or negedge rst_n) if (!rst_n) q <= 0; else q <= d;
endmodule

// Vector stages, a bit select renamed.
module ra_vec (input logic clk_a, clk_b, req, input logic [7:0] d, output logic [7:0] q);
  logic soft_q; always_ff @(posedge clk_a) soft_q <= req;
  logic [1:0] s;
  always_ff @(posedge clk_b or negedge soft_q)
    if (!soft_q) s <= 2'b00;
    else         s <= {s[0], 1'b1};
  logic rst_n; assign rst_n = s[1];
  always_ff @(posedge clk_b or negedge rst_n) if (!rst_n) q <= 0; else q <= d;
endmodule

// The issue's example: a plain rename of the last stage.
module ra_alias (input logic clk_a, clk_b, req, input logic [7:0] d, output logic [7:0] q);
  logic soft_q; always_ff @(posedge clk_a) soft_q <= req;
  logic s1, s2;
  always_ff @(posedge clk_b or negedge soft_q)
    if (!soft_q) begin s1 <= 0; s2 <= 0; end
    else         begin s1 <= 1; s2 <= s1; end
  logic rst_n; assign rst_n = s2;
  always_ff @(posedge clk_b or negedge rst_n) if (!rst_n) q <= 0; else q <= d;
endmodule

// The same, the renamed output read as a synchronous reset.
module ra_alias_sync (input logic clk_a, clk_b, req, input logic [7:0] d,
                      output logic [7:0] q);
  logic soft_q; always_ff @(posedge clk_a) soft_q <= req;
  logic s1, s2;
  always_ff @(posedge clk_b or negedge soft_q)
    if (!soft_q) begin s1 <= 0; s2 <= 0; end
    else         begin s1 <= 1; s2 <= s1; end
  logic rst_n; assign rst_n = s2;
  always_ff @(posedge clk_b) if (!rst_n) q <= 0; else q <= d;
endmodule

// The synchronizer in its own module, renamed onto its output port.
module ra_sync (input logic clk, rst_ni, output logic rst_no);
  logic s1, s2;
  always_ff @(posedge clk or negedge rst_ni)
    if (!rst_ni) begin s1 <= 0; s2 <= 0; end
    else         begin s1 <= 1; s2 <= s1; end
  assign rst_no = s2;
endmodule

module ra_port (input logic clk_a, clk_b, req, input logic [7:0] d, output logic [7:0] q);
  logic soft_q; always_ff @(posedge clk_a) soft_q <= req;
  logic rst_n;
  ra_sync u_sync (.clk(clk_b), .rst_ni(soft_q), .rst_no(rst_n));
  always_ff @(posedge clk_b or negedge rst_n) if (!rst_n) q <= 0; else q <= d;
endmodule

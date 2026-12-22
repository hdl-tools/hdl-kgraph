// #373.3: Quartus `:` hierarchy/loop separator, `set_hierarchy_separator`,
// and `[sdc] hierarchy_separator`.
module msync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module gsync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module sync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module isync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module hsync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module mid(input logic clk, input logic d, output logic q);
  msync u_sync(.clk(clk), .d(d), .q(q));
endmodule

module gmid(input logic clk, input logic d, output logic q);
  if (1) begin : g_on
    hsync u_h(.clk(clk), .d(d), .q(q));
  end
endmodule

module top(
  input logic clk_a, input logic clk_b, input logic d,
  output logic q1, output logic [1:0] qg, output logic [1:0] qa,
  output logic qi, output logic qh
);
  logic a1, ai, ah;
  logic [1:0] ag, aa;
  always_ff @(posedge clk_a) begin
    a1 <= d;
    ag <= {a1, !d};
    aa <= {d, a1};
    ai <= a1 ^ d;
    ah <= a1 ^ !d;
  end
  mid u_top(.clk(clk_b), .d(a1), .q(q1));
  for (genvar i = 0; i < 2; i++) begin : gen_blk
    gsync u_sync(.clk(clk_b), .d(ag[i]), .q(qg[i]));
  end
  sync u_arr[1:0](.clk(clk_b), .d(aa), .q(qa));
  if (1) begin : gen_if
    isync u_gi(.clk(clk_b), .d(ai), .q(qi));
  end
  gmid u_g(.clk(clk_b), .d(ah), .q(qh));
endmodule

// #349: set_false_path get_cells objects naming one element of an instance
// array or one iteration of a generate loop. Every flop is on clk_b and
// captures a_q (clk_a), so each structure holds one crossing per element:
//   u_arr[1:0]   (sync)  an array of constant size (the issue's array)
//   gen_blk      (gsync) a loop with literal bounds, two iterations (the
//                        issue's loop); each iteration's q is its own net
//   gen_p        (psync) a loop bounded by a parameter: bounds not known
//   u_r[1:0]     (rsync) an array whose flop drives an internal net m
//   u_big[64:0]  (bsync) an array past the element cap (64)
//   gen_o/gen_i  (osync) nested loops bounded by the parameter
module sync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module gsync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module psync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module rsync(input logic clk, input logic d, output logic q);
  logic m;
  always_ff @(posedge clk) m <= d;
  assign q = m;
endmodule

module bsync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module osync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module top #(parameter int N = 2) (
    input logic clk_a, input logic clk_b, input logic d,
    output logic [1:0] qa, output logic [1:0] qg, output logic [1:0] qp,
    output logic [1:0] qr, output logic [64:0] qb, output logic [3:0] qo);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  sync u_arr [1:0] (.clk(clk_b), .d(a_q), .q(qa));
  for (genvar i = 0; i < 2; i++) begin : gen_blk
    gsync u_sync(.clk(clk_b), .d(a_q), .q(qg[i]));
  end
  for (genvar i = 0; i < N; i++) begin : gen_p
    psync u_sync(.clk(clk_b), .d(a_q), .q(qp[i]));
  end
  rsync u_r [1:0] (.clk(clk_b), .d(a_q), .q(qr));
  bsync u_big [64:0] (.clk(clk_b), .d(a_q), .q(qb));
  for (genvar i = 0; i < N; i++) begin : gen_o
    for (genvar j = 0; j < N; j++) begin : gen_i
      osync u_s(.clk(clk_b), .d(a_q), .q(qo[2 * i + j]));
    end
  end
endmodule

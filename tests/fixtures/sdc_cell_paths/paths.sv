// #343: set_false_path get_cells objects naming an instance by a path or an
// element. mid holds the synchroniser u_sync and a combinational u_comb; it is
// instantiated as u_top, u_a/u_b (through outer) and the array u_m[1:0], all
// on clk_b, so its input d stands for a1, a2 and am (clk_a). The array
// u_arr[1:0] and the generate loop gen_blk (two iterations) hold sync flops
// too; the unnamed loop holds u_un.
module sync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module comb(input logic i, output logic o);
  assign o = i;
endmodule

module mid(input logic clk, input logic d, output logic q, output logic o);
  sync u_sync(.clk(clk), .d(d), .q(q));
  comb u_comb(.i(d), .o(o));
endmodule

module outer(input logic clk, input logic d, output logic q, output logic o);
  mid u_b(.clk(clk), .d(d), .q(q), .o(o));
endmodule

module top(input logic clk_a, input logic clk_b, input logic d,
           output logic q1, output logic q2, output logic o1, output logic o2,
           output logic [1:0] qm, output logic [1:0] om,
           output logic [1:0] qa, output logic [1:0] qg, output logic [1:0] qu);
  logic a1, a2;
  logic [1:0] am, aa, ag, au;
  always_ff @(posedge clk_a) begin
    a1 <= d;
    a2 <= !d;
    am <= {a1, d};
    aa <= {d, a1};
    ag <= {a2, d};
    au <= {d, a2};
  end
  mid u_top(.clk(clk_b), .d(a1), .q(q1), .o(o1));
  outer u_a(.clk(clk_b), .d(a2), .q(q2), .o(o2));
  mid u_m[1:0](.clk(clk_b), .d(am), .q(qm), .o(om));
  sync u_arr[1:0](.clk(clk_b), .d(aa), .q(qa));
  for (genvar i = 0; i < 2; i++) begin : gen_blk
    sync u_sync(.clk(clk_b), .d(ag[i]), .q(qg[i]));
  end
  for (genvar j = 0; j < 2; j++)
    sync u_un(.clk(clk_b), .d(au[j]), .q(qu[j]));
endmodule

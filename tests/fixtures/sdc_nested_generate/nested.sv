// #371: if-generate and case-generate nested inside a for-generate (SV).
module sync_n(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module sync_e(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module sync_c(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module sync_u(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module top #(parameter int UNK = UNKNOWN_VAL) (
    input logic clk_a, input logic clk_b, input logic d,
    output logic [1:0] q, output logic [1:0] qe,
    output logic [2:0] qc, output logic [1:0] qu);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  for (genvar j = 0; j < 2; j++) begin : outer
    if (j == 0) begin : inner
      sync_n u_sn(.clk(clk_b), .d(a_q), .q(q[j]));
    end else begin : inner_e
      sync_e u_se(.clk(clk_b), .d(a_q), .q(qe[j]));
    end
    if (j == UNK) begin : unk_if
      sync_u u_su(.clk(clk_b), .d(a_q), .q(qu[j]));
    end
  end
  for (genvar k = 0; k < 3; k++) begin : couter
    case (k)
      0, 2: begin : cg
        sync_c u_sc(.clk(clk_b), .d(a_q), .q(qc[k]));
      end
      default: ;
    endcase
  end
endmodule

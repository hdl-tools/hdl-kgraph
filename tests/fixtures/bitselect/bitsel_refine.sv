// One combinational process drives several nets from different inputs
// (#224): a net assigned only from the reader's own state is not launched by
// the other domain the process also reads, and a net assigned from one
// register is launched by that register, not by another one of its domain.
module br_refine (
    input  logic clk_a,
    input  logic clk_b,
    input  logic d_a,
    input  logic d_c,
    input  logic go,
    output logic ctl_q,
    output logic dat_q,
    output logic cc_q
);
    logic a_q;
    always_ff @(posedge clk_a) a_q <= d_a;

    logic c_q;
    always_ff @(posedge clk_a) c_q <= d_c;

    logic st_q;
    always_ff @(posedge clk_b) st_q <= go;

    logic out_ctl, out_dat, out_c;
    always_comb begin
        out_ctl = 1'b0;
        out_dat = 1'b0;
        out_c   = 1'b0;
        if (st_q) begin
            out_ctl = 1'b1;
            out_dat = a_q;
            out_c   = c_q;
        end
    end

    always_ff @(posedge clk_b) begin
        ctl_q <= out_ctl;
        dat_q <= out_dat;
        cc_q  <= out_c;
    end
endmodule

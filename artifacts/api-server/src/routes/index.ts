import { Router, type IRouter } from "express";
import autopilotRouter from "./autopilot";
import healthRouter from "./health";
import factoryRouter from "./factory";

const router: IRouter = Router();

router.use(healthRouter);
router.use(autopilotRouter);
router.use(factoryRouter);

export default router;
